"""Synthetic patient scheduling plans are bounded, durable and read-only."""
import json
import sqlite3

import pytest

import patient_context_schedule as schedule
import patient_priority


@pytest.fixture
def db():
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE patients(project_id INTEGER PRIMARY KEY, is_archived INTEGER)')
    conn.execute('CREATE TABLE messages(project_id INTEGER, posted_at_ts REAL)')
    conn.execute('CREATE INDEX idx_messages_project_time ON messages(project_id, posted_at_ts)')
    yield conn
    conn.close()


def add(db, pid, archived=0, timestamp=None):
    db.execute('INSERT INTO patients VALUES (?,?)', (pid, archived))
    if timestamp is not None:
        db.execute('INSERT INTO messages VALUES (?,?)', (pid, timestamp))


def test_activity_order_matches_shared_key_with_null_ties_and_skips_archives(db):
    rows = [(7, 1, 500), (3, 0, None), (2, 0, 10), (1, 0, 10), (4, 0, 0), (5, 0, -1)]
    for pid, archived, timestamp in rows:
        add(db, pid, archived, timestamp)
    active = [row for row in rows if not row[1]]
    expected = [pid for pid, archived, timestamp in sorted(active, key=lambda r:
        patient_priority.priority_key(r[0], r[2], archived=bool(r[1])))]
    state, actual = None, []
    while True:
        turn = state['turn'] if state is not None else 0
        result = schedule.plan(db, state)
        state = result['next']
        if turn != 3 and result['reason'] == 'cycle_end':
            break
        if turn != 3:
            actual.append(result['project_id'])
    assert actual == expected == [1, 2, 4, 5, 3]


def test_archived_patients_still_progress_on_the_fair_turn(db):
    add(db, 1, 0, 10)
    add(db, 2, 1, 500)
    state, fair, activity = None, [], []
    for _ in range(12):
        turn = state['turn'] if state is not None else 0
        result = schedule.plan(db, state)
        state = result['next']
        if result['project_id'] is None:
            continue
        (fair if turn == 3 else activity).append(result['project_id'])
    assert 2 not in activity and 2 in fair


def test_fair_snapshot_visits_all_existing_patients_despite_reordering_and_new_arrivals(db):
    for pid in range(1, 13):
        add(db, pid, archived=int(pid % 3 == 0), timestamp=pid)
    state, fair, first_upper = None, [], None
    for tick in range(120):
        db.execute('UPDATE messages SET posted_at_ts=? WHERE project_id=?', (1000 + tick, 12 - tick % 3))
        turn = state['turn'] if state is not None else 0
        result = schedule.plan(db, state)
        state = result['next']
        if turn == 3 and result['project_id'] is not None:
            fair.append(result['project_id'])
            if first_upper is None:
                first_upper = state['fair_upper']
                add(db, 13, 0, 9999)
        if 13 in fair:
            break
    assert first_upper == 12
    assert fair == list(range(1, 13)) + list(range(1, 14))


def test_deleted_bound_patient_does_not_extend_fair_cycle(db):
    for pid in (1, 2, 3):
        add(db, pid)
    state = {'version': 1, 'turn': 3, 'activity_after': None, 'fair_after': 0, 'fair_upper': None}
    first = schedule.plan(db, state)
    assert first['project_id'] == 1 and first['next']['fair_upper'] == 3
    db.execute('DELETE FROM patients WHERE project_id=3')
    add(db, 4)
    state = {**first['next'], 'turn': 3}
    second = schedule.plan(db, state)
    assert second['project_id'] == 2
    last = schedule.plan(db, {**second['next'], 'turn': 3})
    assert last['project_id'] is None and last['reason'] == 'cycle_end'
    assert last['next']['fair_after'] == 0 and last['next']['fair_upper'] is None


@pytest.mark.parametrize('value', [True, -1, 4, 2**63, float('nan')])
def test_invalid_turn_is_held(db, value):
    with pytest.raises(ValueError, match='patient_scan_bookmark_invalid'):
        schedule.plan(db, {'version': 1, 'turn': value, 'activity_after': None,
                           'fair_after': 0, 'fair_upper': None})


@pytest.mark.parametrize('change', [
    {'version': True}, {'version': 2}, {'fair_after': True}, {'fair_after': -1},
    {'fair_after': 1}, {'fair_upper': 0}, {'fair_upper': 2**63},
    {'fair_after': 2, 'fair_upper': 1}, {'activity_after': [0, float('nan'), 1]},
    {'activity_after': [0, float('inf'), 1]}, {'activity_after': [0, 10**1000, 1]},
    {'activity_after': [False, 1, 1]}, {'activity_after': [0, 1, True]},
    {'activity_after': [0, 1, -1]}, {'activity_after': [0, 1, 2**63]},
    {'activity_after': [0, '1', 1]}, {'activity_after': [0, None]}, {'extra': 1},
])
def test_malformed_bookmark_never_advances(db, change):
    state = {'version': 1, 'turn': 0, 'activity_after': None, 'fair_after': 0, 'fair_upper': None}
    state.update(change)
    before = repr(state)
    with pytest.raises(ValueError, match='patient_scan_bookmark_invalid'):
        schedule.plan(db, state)
    assert repr(state) == before


def test_no_patients_and_nonfinite_source_are_explicit(db):
    result = schedule.plan(db, None)
    assert result['project_id'] is None and result['exhausted'] and result['reason'] == 'empty'
    add(db, 1, 0, float('inf'))
    with pytest.raises(ValueError, match='patient_scan_source_invalid'):
        schedule.plan(db, None)


@pytest.mark.parametrize('borrowed', [False, True])
def test_plan_borrows_connection_and_uses_only_bounded_selects(db, borrowed):
    add(db, 1, 0, 10)
    db.commit()
    if borrowed:
        db.execute('BEGIN')
    statements = []
    db.set_trace_callback(statements.append)
    changes = db.total_changes
    for turn in (0, 3):
        state = {'version': 1, 'turn': turn, 'activity_after': None, 'fair_after': 0, 'fair_upper': None}
        assert schedule.plan(db, state)['project_id'] == 1
    assert db.in_transaction is borrowed and db.total_changes == changes
    assert statements and all(statement.lstrip().upper().startswith('SELECT ') and
                              'LIMIT 1' in statement.upper() for statement in statements)


def test_two_plans_require_cas_before_advancing(db):
    add(db, 1, 0, 10)
    db.execute('CREATE TABLE bookmark(value TEXT NOT NULL)')
    original = json.dumps({'version': 1, 'turn': 0, 'activity_after': None,
                           'fair_after': 0, 'fair_upper': None}, sort_keys=True)
    db.execute('INSERT INTO bookmark VALUES (?)', (original,))
    first = schedule.plan(db, json.loads(original))
    second = schedule.plan(db, json.loads(original))
    assert first == second and first['project_id'] == 1
    next_value = json.dumps(first['next'], sort_keys=True)
    assert db.execute('UPDATE bookmark SET value=? WHERE value=?', (next_value, original)).rowcount == 1
    assert db.execute('UPDATE bookmark SET value=? WHERE value=?', (next_value, original)).rowcount == 0


def test_lane_rotation_keeps_six_three_one_schedule():
    lanes = [schedule.lane_rotation({"A": 1, "B": 1, "C": 1}, {"cursor": i})[0] for i in range(10)]
    assert lanes == list("AAAAAABBBC")
    # The audit slot keeps its turn for the next unit, counting the units it took in the cursor.
    assert schedule.lane_rotation({"C": 1}, {"cursor": 0}) == ("C", 9, 19)
    assert schedule.lane_rotation({}, {"cursor": 9}) == (None, 9, 0)


def test_rotation_advances_after_selected_slot_and_keeps_backlog_share():
    # Start with A unavailable: selection jumps over A and must advance from B,
    # rather than restarting the search from the original slot on each tick.
    cursor = 0
    observed = []
    turn = 3 + schedule.AUDIT_TURN_UNITS
    for _ in range(2 * turn):
        lane, selected, cursor = schedule.lane_rotation({'B': 1, 'C': 1}, {'cursor': cursor})
        observed.append((lane, selected))
    # Every round still gives the scans their three turns; one audit turn takes up to its bound.
    assert observed == ([('B', 6), ('B', 7), ('B', 8)] + [('C', 9)] * schedule.AUDIT_TURN_UNITS) * 2
    assert cursor == 0
    assert schedule.lane_rotation({'C': 1}, {'cursor': 7}) == ('C', 9, 19)


def _walk(db, priority, calls):
    """The patients ``plan`` returns, as ``(turn, project_id)``, over ``calls`` calls from a new bookmark."""
    state, picked = None, []
    for _ in range(calls):
        turn = state['turn'] if state is not None else 0
        result = schedule.plan(db, state, priority)
        state = result['next']
        picked.append((turn, result['project_id']))
        assert set(state) == {'version', 'turn', 'activity_after', 'fair_after', 'fair_upper'}
    return picked


def test_priority_patients_come_first_on_the_activity_turns_then_every_other_patient(db):
    # P-1 (#549): 4 and 5 have the oldest activity, yet a priority set puts them first in each walk,
    # in activity order among themselves; the rest follow in the plain order and the walk then restarts.
    for pid, timestamp in ((1, 50), (2, 40), (3, 30), (4, 20), (5, 10)):
        add(db, pid, 0, timestamp)
    activity = [pid for turn, pid in _walk(db, frozenset({5, 4, 99}), 12) if turn != 3]
    assert activity == [4, 5, 1, 2, 3, None, 4, 5, 1]
    # the stored cursor is the plain [archived, timestamp, project_id] of the patient returned
    after = schedule.plan(db, None, {4, 5})['next']['activity_after']
    assert after == [0, 20, 4]


def test_without_a_priority_set_the_order_and_statements_are_unchanged(db):
    for pid, timestamp in ((1, 50), (2, None), (3, 30), (4, 30), (5, 0)):
        add(db, pid, int(pid == 5), timestamp)
    statements = []
    db.set_trace_callback(statements.append)
    plain = _walk(db, None, 10)
    plain_statements, statements[:] = list(statements), []
    for empty in (frozenset(), (), [True, 0, -1]):
        assert _walk(db, empty, 10) == plain
        assert statements == plain_statements
        statements[:] = []
    assert [pid for turn, pid in plain if turn != 3] == [1, 3, 4, 2, None, 1, 3, 4]


def test_the_fair_turn_keeps_its_place_and_walks_every_patient_with_a_priority_set(db):
    for pid in range(1, 7):
        add(db, pid, 0, pid)
    picked = _walk(db, frozenset({1}), 24)
    assert [turn for turn, _pid in picked] == [0, 1, 2, 3] * 6
    fair = [pid for turn, pid in picked if turn == 3]
    assert fair == [pid for turn, pid in _walk(db, None, 24) if turn == 3] == [1, 2, 3, 4, 5, 6]
    activity = [pid for turn, pid in picked if turn != 3]
    assert activity[:8] == [1, 6, 5, 4, 3, 2, None, 1]


def test_the_priority_set_needs_a_readable_home_care_ledger_and_is_reused(db, monkeypatch):
    from types import SimpleNamespace

    import homecare_visit_priority
    import patient_context_refresh_selection as selection

    db.execute('CREATE TABLE followup_items(project_id INTEGER, closed_at REAL)')
    db.executemany('INSERT INTO followup_items VALUES (?,?)', [(3, None), (4, 1.0), (3, None)])
    reads = []

    def read(root, now, **kwargs):
        reads.append(now)
        return frozenset({7}), 'ok'
    monkeypatch.setattr(homecare_visit_priority, 'read_visit_projects', read)
    ledger = SimpleNamespace(db=db)
    assert selection._priority_projects(ledger, 100.0) == {3, 7}
    assert selection._priority_projects(ledger, 200.0) == {3, 7} and reads == [100.0]
    # no ledger, or a read that fails, keeps the plain order (no set) and never raises
    for outcome in ((None, 'missing'), (None, 'unreadable')):
        monkeypatch.setattr(homecare_visit_priority, 'read_visit_projects', lambda *a, o=outcome, **k: o)
        assert selection._priority_projects(SimpleNamespace(db=db), 100.0) is None

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError('synthetic')
    monkeypatch.setattr(homecare_visit_priority, 'read_visit_projects', broken)
    assert selection._priority_projects(SimpleNamespace(db=db), 100.0) is None


def test_priority_cache_expires_at_site_midnight(db, monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    import homecare_visit_priority
    import patient_context_refresh_selection as selection
    from site_time import JST

    midnight = datetime(2026, 3, 11, tzinfo=JST).timestamp()
    reads = []

    def read(root, now, ledger_db):
        reads.append(now)
        return frozenset({1 if now < midnight else 2}), 'ok'

    monkeypatch.setattr(homecare_visit_priority, 'priority_projects', read)
    ledger = SimpleNamespace(db=db)
    assert selection._priority_projects(ledger, midnight - 1) == {1}
    assert selection._priority_projects(ledger, midnight) == {2}
    assert selection._priority_projects(ledger, midnight + 1) == {2}
    assert reads == [midnight - 1, midnight]
