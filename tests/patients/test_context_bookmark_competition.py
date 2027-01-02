"""Keep clinical source scans independent of another patient's scan bookmark."""
from contextlib import closing

import pytest

from ledger import Ledger
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import patient_context_schedule as schedule
from test_patient_context_refresh import document, runtime, seed, step

__all__ = ['runtime']


@pytest.mark.parametrize('lane', ['B', 'C'])
@pytest.mark.parametrize('drift', ['bookmark', 'unit_progress', 'metadata', 'bad_bookmark'])
def test_other_patient_bookmark_does_not_reject_selected_source(runtime, monkeypatch, lane, drift):
    led, clock, calls = runtime
    posted_at = '2026-10-17T22:00:00+09:00'
    seed(led, mid=1, pid=1, posted_at=posted_at)
    if lane == 'C':
        first = step(runtime)
        assert first['status'] == 'progressed' and first['lane'] == 'B'
        assert document(led, state.SCAN)['complete']
        assert not document(led, state.SCAN)['audited']
    seed(led, mid=2, pid=2, proof=False, posted_at=posted_at)
    content, meta = state._latest(led.db, state.PROGRESS, 0)
    # Start this selection at patient 1; preserve the real B/C lane rotation.
    state._replace(led, state.PROGRESS, 0, {**content, 'patient_scan': None}, meta)
    led.db.commit()
    # The fair turn reserves patient 1 from the bookmark; the worker's own run on it would not move it.
    led.__dict__.pop(refresh._PREFER, None)
    before = document(led, state.PROGRESS), document(led, state.SCAN), len(calls)
    select = refresh._select_patient
    write_readiness = readiness._readiness_for_write
    observed = {}
    db_path = led.db.execute('PRAGMA database_list').fetchone()[2]

    with closing(Ledger(db_path)) as other:
        def select_then_other_bookmark(*args, **kwargs):
            selected = select(*args, **kwargs)
            best, pid, rotation, *_ = selected
            assert pid == 1 and schedule.lane_rotation(best, rotation[0])[0] == lane
            snapshot, _, published = best[lane]
            assert snapshot['_readiness_proof'] is not None
            observed['source_sig'] = snapshot['source_sig']
            assert state._published_version(led.db, pid) == published
            old_content, old_meta = state._latest(other.db, state.PROGRESS, 0)
            assert (old_content, old_meta) == rotation
            next_patient = schedule.plan(other.db, old_content['patient_scan'])
            assert next_patient['project_id'] == 2
            advanced = refresh._advance_patient_scan(other, rotation, next_patient['next'],
                                                     clock.mono + 600, lambda: True)
            assert advanced is not None and advanced[0]['patient_scan'] != old_content['patient_scan']
            assert {key: value for key, value in advanced[0].items() if key != 'patient_scan'} == {
                key: value for key, value in old_content.items() if key != 'patient_scan'}
            assert advanced[1] == old_meta
            if drift == 'unit_progress':
                state._replace(other, state.PROGRESS, 0,
                               {**advanced[0], 'cursor': (advanced[0].get('cursor', 0) + 1) % 10,
                                'units': advanced[0].get('units', 0) + 1}, advanced[1])
                other.db.commit()
            elif drift == 'metadata':
                state._replace(other, state.PROGRESS, 0, advanced[0],
                               {**advanced[1], 'synthetic_other_owner': True})
                other.db.commit()
            elif drift == 'bad_bookmark':
                state._replace(other, state.PROGRESS, 0,
                               {**advanced[0], 'patient_scan': {'version': False}}, advanced[1])
                other.db.commit()
            observed['rotation'] = state._latest(other.db, state.PROGRESS, 0)
            assert state._published_version(led.db, pid) == published
            assert document(led, state.PROGRESS) == before[0]
            assert document(led, state.SCAN) == before[1]
            return selected

        def verified_write(*args, **kwargs):
            result = write_readiness(*args, **kwargs)
            if 'verified' not in observed:
                assert result[0] == 'verified'
                assert result[1]['source_sig'] == observed['source_sig']
                observed['verified'] = True
            return result

        monkeypatch.setattr(refresh, '_select_patient', select_then_other_bookmark)
        monkeypatch.setattr(readiness, '_readiness_for_write', verified_write)
        result = step(runtime)

    assert observed['verified'], 'the competing bookmark must not invalidate clinical evidence'
    after = state._latest(led.db, state.PROGRESS, 0)
    if drift != 'bookmark':
        assert result['status'] == 'deferred' and result['done'] == 0
        assert after == observed['rotation']
        assert (document(led, state.PROGRESS), document(led, state.SCAN), len(calls)) == before
        return
    assert result['status'] == 'progressed' and result['lane'] == lane and result['done'] == 1, result
    assert after[0]['patient_scan'] == observed['rotation'][0]['patient_scan']
    assert after[0]['units'] == observed['rotation'][0].get('units', 0) + 1
    assert len(calls) == before[2] + (lane == 'B')
    scan = document(led, state.SCAN)
    assert scan['complete'] and scan['audited'] == (lane == 'C')
    assert document(led, state.PROGRESS, pid=2) is None
    assert document(led, state.SCAN, pid=2) is None


HINT = {'role': 'any', 'after': 0, 'candidate': 1, 'wrapped': False}


def _stored_rotation(led):
    """Store a rotation row holding both roles' bookmarks and hints; return it as a reservation reads it."""
    turn = schedule.advance_turn(None)
    state._replace(led, state.PROGRESS, 0, {
        'cursor': 3, 'units': 5, 'patient_scan': turn, 'patient_scan_local': turn,
        'patient_scan_idle': HINT, 'patient_scan_local_idle': {**HINT, 'role': 'local'}}, {})
    led.db.commit()
    return state._latest(led.db, state.PROGRESS, 0)


def _claimed(content, *cleared):
    """The row after a peer's claim: the lane turn it took, and its role's idle hint cleared."""
    kept = {key: value for key, value in content.items() if key not in cleared}
    return {**kept, 'cursor': content['cursor'] + 1, 'units': content['units'] + 1}


def _peer_row(content, meta, drift):
    moved = schedule.advance_turn(schedule.advance_turn(None))
    if drift == 'claim':
        return _claimed(content), meta
    if drift == 'claim_clearing_scan_hint':
        return _claimed(content, 'patient_scan_idle'), meta
    if drift == 'claim_clearing_local_hint':
        return _claimed(content, 'patient_scan_local_idle'), meta
    if drift == 'new_idle_hint':
        return {**_claimed(content), 'patient_scan_idle': {**HINT, 'candidate': 3}}, meta
    if drift == 'cursor_only':
        return {**content, 'cursor': 9}, meta
    if drift == 'rewind':
        return {**_claimed(content), 'units': 1}, meta
    if drift == 'same_bookmark':
        return {**content, 'patient_scan': moved}, meta
    if drift == 'same_bookmark_and_claim':
        return {**_claimed(content), 'patient_scan': moved}, meta
    if drift == 'other_bookmark':
        return {**content, 'patient_scan_local': moved}, meta
    if drift == 'metadata':
        return content, {**meta, 'synthetic_other_owner': True}
    assert drift == 'unknown_field'
    return {**content, 'synthetic_other_owner': True}, meta


@pytest.mark.parametrize('key,drift,accepted', [
    ('patient_scan', 'claim', True),
    ('patient_scan', 'claim_clearing_scan_hint', True),
    ('patient_scan', 'claim_clearing_local_hint', True),
    ('patient_scan', 'cursor_only', False),
    ('patient_scan', 'rewind', False),
    ('patient_scan', 'new_idle_hint', False),
    ('patient_scan_local', 'claim', True),
    ('patient_scan_idle', 'claim_clearing_local_hint', True),
    # A claim cleared the hint this write would put back from its old value.
    ('patient_scan_idle', 'claim_clearing_scan_hint', False),
    ('patient_scan', 'same_bookmark', False),
    ('patient_scan', 'same_bookmark_and_claim', False),
    ('patient_scan', 'other_bookmark', False),
    ('patient_scan', 'metadata', False),
    ('patient_scan', 'unknown_field', False),
])
def test_bookmark_write_yields_to_a_reservation_and_not_to_a_claim(runtime, key, drift, accepted):
    """A peer's claim (written outside the selection lock) keeps every field it wrote and does not
    refuse the bookmark; a second-connection write of the bookmark itself, or of anything no claim
    writes, still fails the CAS with the fixed reason and is left as it is."""
    led, clock, _ = runtime
    seed(led, mid=1, pid=1)
    expected = _stored_rotation(led)
    value = ({**HINT, 'wrapped': True} if key.endswith('_idle')
             else schedule.advance_turn(expected[0][key]))
    db_path = led.db.execute('PRAGMA database_list').fetchone()[2]
    with closing(Ledger(db_path)) as other:
        content, meta = _peer_row(*state._latest(other.db, state.PROGRESS, 0), drift)
        state._replace(other, state.PROGRESS, 0, content, meta)
        other.db.commit()
        peer = state._latest(other.db, state.PROGRESS, 0)
        observed = {}
        advanced = refresh._advance_patient_scan(led, expected, value, clock.mono + 600,
                                                 lambda: True, observed_out=observed, key=key)
        after = state._latest(other.db, state.PROGRESS, 0)
    if not accepted:
        assert advanced is None and observed['scan_refusal'] == 'bookmark_cas'
        assert after == peer
        return
    assert 'scan_refusal' not in observed
    assert advanced == after == ({**peer[0], key: value}, peer[1])


def test_peer_claim_during_reservation_does_not_interrupt_the_scan(runtime, monkeypatch):
    """Reproduction: a peer claimed another patient's unit between this worker's read of the
    rotation row and its bookmark write. The pass was dropped as ``bookmark_cas`` and paced for a
    minute with a unit ready; it now reserves, selects and claims after the peer's turn."""
    led, clock, _ = runtime
    for pid in (1, 2):
        seed(led, mid=pid, pid=pid)
    first = step(runtime)
    assert first['status'] == 'progressed' and first['lane'] == 'B'
    led.__dict__.pop(refresh._PREFER, None)   # the fair turn reserves from the bookmark
    plan = schedule.plan
    peer = {}
    db_path = led.db.execute('PRAGMA database_list').fetchone()[2]

    with closing(Ledger(db_path)) as other:
        def plan_then_peer_claim(db, bookmark, priority=None):
            if not peer:
                content, meta = state._latest(other.db, state.PROGRESS, 0)
                state._replace(other, state.PROGRESS, 0, _claimed(content), meta)
                other.db.commit()
                peer['row'] = state._latest(other.db, state.PROGRESS, 0)
            return plan(db, bookmark, priority)

        monkeypatch.setattr(schedule, 'plan', plan_then_peer_claim)
        result = step(runtime)

    assert peer, 'the reservation must have read the candidate order'
    assert result['status'] == 'progressed' and result['done'] == 1, result
    assert 'scan_refusal' not in result and result['scan_interrupts'] == 0
    # The peer's turn is kept, and this worker's own claim follows it.
    assert state._latest(led.db, state.PROGRESS, 0)[0]['units'] == peer['row'][0]['units'] + 1


def test_competing_connection_bookmark_write_reports_cas_refusal(runtime):
    """A real second-connection bookmark write makes the stale expected
    tuple fail the CAS check with the fixed bookmark_cas reason."""
    led, clock, _ = runtime
    seed(led, mid=1, pid=1)
    expected = state._latest(led.db, state.PROGRESS, 0)
    db_path = led.db.execute('PRAGMA database_list').fetchone()[2]
    with closing(Ledger(db_path)) as other:
        content, meta = state._latest(other.db, state.PROGRESS, 0)
        state._replace(other, state.PROGRESS, 0, {**content, 'cursor': 9}, meta)
        other.db.commit()
        observed = {}
        assert refresh._advance_patient_scan(
            led, expected, schedule.advance_turn(None), clock.mono + 600,
            lambda: True, observed_out=observed) is None
    assert observed['scan_refusal'] == 'bookmark_cas'
    assert state._latest(led.db, state.PROGRESS, 0)[0]['cursor'] == 9
