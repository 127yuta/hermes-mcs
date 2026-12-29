"""Synthetic investigation of caller-connection state after claim write failures."""
from contextlib import closing, nullcontext
import json
import sqlite3
from types import SimpleNamespace

import cloud_history_scope
import extract_llm_carry
import extract_llm_errors
import extract_llm_resident
import extract_llm_runner
import extract_llm_selection
import extract_llm_source_contract

import pytest

import extract_llm as worker
from extract_testkit import _ledger, _message


class FailingConnection:
    def __init__(self, db, boundary, clock=None):
        self.db = db
        self.boundary = boundary
        self.clock = clock
        self.failure = sqlite3.OperationalError(f'synthetic {boundary} completion failure')
        self.reached = 0

    def __getattr__(self, name):
        return getattr(self.db, name)

    def execute(self, sql, *args):
        result = self.db.execute(sql, *args)
        command = sql.lstrip().split()[0]
        if command == 'BEGIN' and self.clock is not None:
            self.clock.now += 12
        if ((self.boundary == 'write' and command in ('DELETE', 'UPDATE', 'INSERT'))
                or (self.boundary == 'begin' and command == 'BEGIN')
                or (self.boundary == 'read' and command == 'SELECT')):
            result.close()
            self.reached += 1
            raise self.failure
        return result

    def commit(self):
        if self.boundary in ('commit', 'committed'):
            if self.boundary == 'committed':
                self.db.commit()
            self.reached += 1
            raise self.failure
        return self.db.commit()


def setup_claim(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.save_messages([_message(body='完全合成のトランザクション対象')])
    row = dict(ledger.db.execute('SELECT * FROM messages WHERE message_id=1').fetchone())
    lease = worker._claim(ledger, row)
    assert lease is not None
    return ledger, row, lease


@pytest.mark.parametrize('operation', ['release', 'renew'])
@pytest.mark.parametrize('boundary', ['write', 'commit'])
def test_claim_cleanup_failure_rolls_back_and_allows_retry(tmp_path, monkeypatch, operation, boundary):
    ledger, row, lease = setup_claim(tmp_path)
    real = ledger.db
    proxy = FailingConnection(real, boundary)
    ledger.db = proxy
    monkeypatch.setattr(worker, 'llm_extract', lambda *a, **kw: pytest.fail('no model call'))
    monkeypatch.setattr(extract_llm_runner, 'llm_extract', worker.llm_extract)
    try:
        with pytest.raises(sqlite3.OperationalError):
            (worker._release if operation == 'release' else worker._renew)(ledger, row, lease)
        assert proxy.reached == 1
        assert not real.in_transaction
        assert real.execute("SELECT COUNT(*) FROM fetch_jobs WHERE kind='extract_claim'").fetchone()[0] == 1
        ledger.db = real
        result = (worker._release if operation == 'release' else worker._renew)(ledger, row, lease)
        assert not real.in_transaction
        assert (result is None) if operation == 'release' else result is not None
        assert real.execute("SELECT COUNT(*) FROM fetch_jobs WHERE kind='extract_claim'").fetchone()[0] == (0 if operation == 'release' else 1)
        monkeypatch.setattr(worker, '_writer_current', lambda **kwargs: False)
        monkeypatch.setattr(extract_llm_carry, '_writer_current', worker._writer_current)
        monkeypatch.setattr(extract_llm_errors, '_writer_current', worker._writer_current)
        monkeypatch.setattr(extract_llm_resident, '_writer_current', worker._writer_current)
        monkeypatch.setattr(extract_llm_runner, '_writer_current', worker._writer_current)
        monkeypatch.setattr(extract_llm_selection, '_writer_current', worker._writer_current)
        monkeypatch.setattr(extract_llm_source_contract, '_writer_current', worker._writer_current)
        resumed = worker.run_pending(ledger, limit=1)
        assert resumed.get('updated') and not resumed.get('transaction_active')
    finally:
        ledger.db = real
        ledger.close()


@pytest.mark.parametrize('boundary', ['write', 'commit'])
def test_claim_failure_rolls_back_owned_transaction(tmp_path, boundary):
    ledger, row, _lease = setup_claim(tmp_path)
    real = ledger.db
    with real:
        real.execute("DELETE FROM fetch_jobs WHERE kind='extract_claim'")
    proxy = FailingConnection(real, boundary)
    ledger.db = proxy
    try:
        with pytest.raises(sqlite3.OperationalError):
            worker._claim(ledger, row)
        assert proxy.reached == 1
        assert not real.in_transaction
        assert real.execute("SELECT COUNT(*) FROM fetch_jobs WHERE kind='extract_claim'").fetchone()[0] == 0
    finally:
        ledger.db = real
        ledger.close()


@pytest.mark.parametrize('operation', ['release', 'renew', 'claim'])
def test_claim_helpers_leave_caller_transaction_untouched(tmp_path, operation):
    ledger, row, lease = setup_claim(tmp_path)
    try:
        ledger.db.execute('BEGIN IMMEDIATE')
        ledger.db.execute("UPDATE messages SET sender_name='synthetic-caller' WHERE message_id=1")
        changes = ledger.db.total_changes
        if operation == 'claim':
            assert worker._claim(ledger, row) is None
        else:
            assert (worker._release if operation == 'release' else worker._renew)(ledger, row, lease) is None
        assert ledger.db.in_transaction and ledger.db.total_changes == changes
        ledger.db.rollback()
        assert ledger.db.execute("SELECT sender_name FROM messages WHERE message_id=1").fetchone()[0] != 'synthetic-caller'
    finally:
        ledger.close()


@pytest.mark.parametrize('operation', ['release', 'hold', 'renew'])
def test_rollback_failure_preserves_original_write_error(tmp_path, operation):
    ledger, row, lease = setup_claim(tmp_path)
    real = ledger.db
    if operation == 'hold':
        row['_commit_hold'] = True

    class FailedRollback(FailingConnection):
        def rollback(self):
            raise sqlite3.OperationalError('synthetic secondary rollback failure')

    ledger.db = FailedRollback(real, 'write')
    try:
        with pytest.raises(sqlite3.OperationalError, match='synthetic write completion failure') as caught:
            (worker._renew if operation == 'renew' else worker._release)(ledger, row, lease)
        assert caught.value is ledger.db.failure
        assert real.in_transaction  # A failed rollback is never claimed to have recovered.
    finally:
        real.rollback()
        ledger.db = real
        ledger.close()


@pytest.fixture
def timed_claim(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=1_900_000_000.0)
    clock.time = lambda: clock.now
    for module in (extract_llm_errors, extract_llm_carry, extract_llm_source_contract, cloud_history_scope):
        monkeypatch.setattr(module, 'time', clock)
    ledger, row, lease = setup_claim(tmp_path)
    with closing(ledger), closing(sqlite3.connect(tmp_path / 'ledger.db', timeout=0)) as peer:
        peer.row_factory = sqlite3.Row
        ledger.db.execute('PRAGMA busy_timeout=0')
        yield ledger, row, lease, clock, peer


def saved_claim(peer):
    return peer.execute("SELECT * FROM fetch_jobs WHERE kind='extract_claim'").fetchone()


def interrupt_lease_write(ledger, row, lease, boundary='write', *, clock=None, operation=worker._release):
    real = ledger.db
    ledger.db = FailingConnection(real, boundary, clock)
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            operation(ledger, row, lease)
        assert caught.value is ledger.db.failure and ledger.db.reached == 1
        assert not real.in_transaction
    finally:
        ledger.db = real


@pytest.mark.parametrize('boundary,hold,bound,delay', [
    ('busy', True, False, 13), ('begin', True, False, 13), ('read', True, False, -5),
    ('write', worker.REVIVE_COOLDOWN_S, True, 13), ('commit', worker.REVIVE_COOLDOWN_S, False, 13),
    ('write', True, False, 61),
])
def test_hold_retry_keeps_the_first_deadline_and_binding(timed_claim, boundary, hold, bound, delay):
    ledger, row, lease, clock, peer = timed_claim
    original = saved_claim(peer)
    row.update(_commit_hold=hold, _hold_input_bound=bound)
    clock.now += 10
    target = clock.now + (worker._PREPARE_HOLD_S if hold is True else hold)
    if boundary == 'busy':
        peer.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.OperationalError) as caught:
            worker._release(ledger, row, lease)
        assert caught.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        peer.rollback()
    else:
        interrupt_lease_write(ledger, row, lease, boundary)
    assert not ledger.db.in_transaction and saved_claim(peer) == original
    clock.now += delay
    worker._release(ledger, row, lease)
    held = saved_claim(peer)
    assert held['next_try'] == target and held['updated_at'] == clock.now
    payload = json.loads(held['payload'])
    assert payload['owner_token'] == row['_claim_token']
    assert payload.get('binding') == (row['_source_binding'] if bound else None)
    assert not ledger.db.in_transaction and '_commit_hold' not in row and '_hold_input_bound' not in row


def test_carried_refusal_after_busy_delete_delays_reclaim_until_the_new_deadline(timed_claim):
    ledger, row, lease, clock, peer = timed_claim
    clock.now = lease - 90

    def refuse(*, settled, shadow):
        row['_commit_hold'] = True
        settled['deferred'] += 1

    carry = [(row, lease, refuse)]
    original = saved_claim(peer)
    with peer:
        peer.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.OperationalError) as caught:
            worker._settle_carry(ledger, carry, final=False, lock_context=nullcontext(False), report=False)
        assert caught.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
    assert carry == [(row, lease, refuse)] and not ledger.db.in_transaction and saved_claim(peer) == original
    clock.now += 2
    settled, count, _ = worker._settle_carry(ledger, carry, final=False, lock_context=nullcontext(True), report=False)
    assert count == settled['deferred'] == 1 and not carry
    target = clock.now + worker._PREPARE_HOLD_S
    held = saved_claim(peer)
    assert held['next_try'] == target and held['updated_at'] == clock.now
    fresh = dict(ledger.db.execute('SELECT * FROM messages WHERE message_id=1').fetchone())
    clock.now = target - 0.001
    assert worker._claim(ledger, fresh) is None
    clock.now = target
    assert worker._claim(ledger, fresh) is not None


def test_new_hold_starting_at_zero_keeps_its_binding_on_another_failure(timed_claim):
    ledger, row, lease, clock, peer = timed_claim
    interrupt_lease_write(ledger, row, lease)
    clock.now = 0.0  # Only None represents an interrupted DELETE.
    row.update(_commit_hold=worker.REVIVE_COOLDOWN_S, _hold_input_bound=True)
    interrupt_lease_write(ledger, row, lease, 'begin')
    clock.now += 13
    row.update(_commit_hold=True, _hold_input_bound=False)
    worker._release(ledger, row, lease)
    held = saved_claim(peer)
    assert held['next_try'] == worker.REVIVE_COOLDOWN_S and held['updated_at'] == clock.now
    assert json.loads(held['payload'])['binding'] == row['_source_binding']


@pytest.mark.parametrize('failed_delete', [False, True])
def test_retry_after_renewal_uses_the_time_of_the_first_update(timed_claim, failed_delete):
    ledger, row, lease, clock, peer = timed_claim
    if failed_delete:
        interrupt_lease_write(ledger, row, lease)
    clock.now += 30
    renewed = worker._renew(ledger, row, lease)
    assert renewed is not None and renewed > lease and saved_claim(peer)['updated_at'] == clock.now
    clock.now += 1
    changes = ledger.db.total_changes
    assert worker._renew(ledger, row, renewed) == renewed
    assert ledger.db.total_changes == changes
    row['_commit_hold'] = True
    target = clock.now + 12 + worker._PREPARE_HOLD_S
    interrupt_lease_write(ledger, row, renewed, clock=clock)
    clock.now += 13
    worker._release(ledger, row, renewed)
    held = saved_claim(peer)
    assert held['next_try'] == target and held['updated_at'] == clock.now


@pytest.mark.parametrize('boundary', ['write', 'commit', 'committed'])
def test_uncertain_renewal_keeps_the_original_release_identity(timed_claim, boundary):
    ledger, row, lease, clock, peer = timed_claim
    interrupt_lease_write(ledger, row, lease)
    original = row.copy()
    clock.now += 30
    interrupt_lease_write(ledger, row, lease, boundary, operation=worker._renew)
    assert row == original
    before = saved_claim(peer)
    clock.now += 2
    row['_commit_hold'] = True
    worker._release(ledger, row, lease)
    assert not ledger.db.in_transaction
    if boundary == 'committed':
        assert before['next_try'] > lease and saved_claim(peer) == before
    else:
        assert before['next_try'] == lease and saved_claim(peer)['next_try'] == clock.now + worker._PREPARE_HOLD_S


@pytest.mark.parametrize('changed', [False, True])
def test_final_release_after_failed_delete_follows_only_our_renewal(timed_claim, changed):
    ledger, row, lease, clock, peer = timed_claim
    interrupt_lease_write(ledger, row, lease)
    clock.now += 30
    renewed = worker._renew(ledger, row, lease)
    assert renewed is not None and renewed > lease
    if changed:
        with peer:
            peer.execute("UPDATE fetch_jobs SET updated_at=updated_at+1 WHERE kind='extract_claim'")
    before = saved_claim(peer)
    carry = [(row, renewed, lambda **kw: pytest.fail('no adoption on exit'))]
    settled, count, _ = worker._settle_carry(
        ledger, carry, final=True, write=False, lock_context=nullcontext(True), report=False)
    assert not carry and count == 0 and settled['defer_reasons'] == {'update_fence': 1}
    assert not ledger.db.in_transaction and saved_claim(peer) == (before if changed else None)


@pytest.mark.parametrize('boundary', ['committed', 'same_time', 'returned'])
def test_retry_leaves_a_committed_hold_at_the_original_expiry(timed_claim, boundary):
    ledger, row, lease, clock, peer = timed_claim
    if boundary != 'same_time':
        clock.now = lease - worker._PREPARE_HOLD_S
    row['_commit_hold'] = lease - clock.now
    if boundary == 'returned':
        worker._release(ledger, row, lease)
    else:
        interrupt_lease_write(ledger, row, lease, 'committed')
    held = saved_claim(peer)
    assert held['next_try'] == lease and held['updated_at'] == clock.now
    with peer:
        peer.execute("UPDATE messages SET sender_name='changed' WHERE message_id=1")
    clock.now += 13
    changes = ledger.db.total_changes
    worker._release(ledger, row, lease)
    assert saved_claim(peer) == held and ledger.db.total_changes == changes and not ledger.db.in_transaction


@pytest.mark.parametrize('operation', ['delete', 'hold', 'renew'])
@pytest.mark.parametrize('change', [
    "UPDATE fetch_jobs SET updated_at=updated_at+1 WHERE kind='extract_claim'",
    "UPDATE fetch_jobs SET state='failed' WHERE kind='extract_claim'",
    "UPDATE fetch_jobs SET payload=json_set(payload,'$.ver',-1) WHERE kind='extract_claim'",
    "UPDATE fetch_jobs SET payload=json_set(payload,'$.binding','changed') WHERE kind='extract_claim'",
])
def test_retry_preserves_a_changed_claim_even_with_the_same_owner_and_expiry(timed_claim, operation, change):
    ledger, row, lease, clock, peer = timed_claim
    row['_commit_hold'] = operation == 'hold'
    interrupt_lease_write(ledger, row, lease)
    with peer:
        peer.execute(change)
    before = saved_claim(peer)
    clock.now += 13
    if operation == 'renew':
        original = row.copy()
        assert worker._renew(ledger, row, lease) is None and row == original
        row['_commit_hold'] = True
    worker._release(ledger, row, lease)
    assert not ledger.db.in_transaction and saved_claim(peer) == before


@pytest.mark.parametrize('locked', [False, True])
def test_old_carry_leaves_same_expiry_successor_free_to_hold(timed_claim, locked):
    ledger, row, lease, clock, peer = timed_claim
    interrupt_lease_write(ledger, row, lease, 'committed')
    assert saved_claim(peer) is None
    clock.now += 13
    # Selection reads a fresh message. Copying the previous worker's row would retain its retry state.
    fresh = dict(ledger.db.execute('SELECT * FROM messages WHERE message_id=1').fetchone())
    assert worker._claim(ledger, fresh, lease - clock.now) == lease
    assert fresh['_claim_token'] != row['_claim_token']
    fresh.update(_commit_hold=worker.REVIVE_COOLDOWN_S, _hold_input_bound=True)
    successor = saved_claim(peer)
    clock.now += 2
    carry = [(row, lease, lambda **kw: pytest.fail('old result adopted after a new claim'))]
    _, count, _ = worker._settle_carry(
        ledger, carry, final=False, lock_context=nullcontext(locked), report=False)
    assert not carry and count == 0 and saved_claim(peer) == successor
    clock.now += 2
    worker._release(ledger, fresh, lease)
    held = saved_claim(peer)
    assert held['next_try'] == clock.now + worker.REVIVE_COOLDOWN_S
    payload = json.loads(held['payload'])
    assert payload['owner_token'] == fresh['_claim_token']
    assert payload['binding'] == fresh['_source_binding']
    assert not ledger.db.in_transaction


def test_retry_cannot_consume_a_successors_hold_on_the_same_dictionary(timed_claim):
    ledger, row, lease, clock, peer = timed_claim
    initial_owner = row['_claim_token']
    interrupt_lease_write(ledger, row, lease, 'committed')
    assert saved_claim(peer) is None
    clock.now += 13
    assert worker._claim(ledger, row, lease - clock.now) == lease
    assert row['_claim_token'] != initial_owner
    row.update(_commit_hold=worker.REVIVE_COOLDOWN_S, _hold_input_bound=True)
    successor = saved_claim(peer)
    worker._release(ledger, row, lease)
    assert saved_claim(peer) == successor and not ledger.db.in_transaction
    assert row['_commit_hold'] == worker.REVIVE_COOLDOWN_S and row['_hold_input_bound'] is True


@pytest.mark.parametrize('first_hold', [True, False])
@pytest.mark.parametrize('changed_body', [False, True])
def test_hold_retry_distinguishes_lost_cloud_history_from_a_changed_body(timed_claim, first_hold, changed_body):
    ledger, row, lease, clock, peer = timed_claim
    with peer:
        peer.execute('UPDATE messages SET first_seen=?,notified_at=NULL', (clock.now - 1200,))
        peer.execute('UPDATE message_revisions SET observed_at=?', (clock.now - 1200,))
    row.update(_cloud_background=True, _commit_hold=first_hold,
               _cloud_history_snapshot=cloud_history_scope.history_thread_snapshot(ledger.db, 1, 1))
    assert extract_llm_errors._source_writable(ledger.db, row) and worker._owns_current_source(ledger, row, lease)
    original = saved_claim(peer)
    interrupt_lease_write(ledger, row, lease)
    clock.now += 13
    row['_commit_hold'] = True
    with peer:
        peer.execute('UPDATE messages SET notified_at=? WHERE message_id=1', (clock.now,))
        if changed_body:
            peer.execute('UPDATE messages SET content_hash=? WHERE message_id=1', ('f' * 64,))
    assert not cloud_history_scope.history_target_ready(ledger.db, 1, 1)
    worker._release(ledger, row, lease)
    assert not ledger.db.in_transaction and saved_claim(peer) == (None if changed_body else original)
