"""A unit refused before its request was sent waits, and the patient's other work goes on."""
import json

import pytest

import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_unit as unit
from test_patient_context_refresh import CFG, document, finish, runtime, seed, step

__all__ = ['runtime']

REFUSED = 'patient_context_cloud_not_sent'
KEPT = (state.SCAN, state.CHUNK, state.KIND)


@pytest.fixture
def refused(monkeypatch):
    """Refuse the unit keys the test names; every scan asked for is listed in order."""
    keys, asked = set(), []
    infer = unit._Unit.infer

    def guarded(self, fn, *, unit_key, **kwargs):
        if unit_key.startswith('scan:'):
            asked.append(unit_key)
        if unit_key in keys:
            raise state.Deferred(REFUSED)
        return infer(self, fn, unit_key=unit_key, **kwargs)
    monkeypatch.setattr(unit._Unit, 'infer', guarded)
    return keys, asked


def _rows(led):
    return [tuple(row) for row in led.db.execute(
        'SELECT * FROM artifacts WHERE kind IN (?,?,?) ORDER BY artifact_id', KEPT)]


def _two_sources(runtime, refused):
    """Two sources of one patient; the newer one is refused twice in a row and then waits."""
    led, _, _ = runtime
    keys, asked = refused
    seed(led, mid=1, body='本人は合成の自宅で生活しています。')
    seed(led, mid=2, body='本人は合成の施設へ通っています。')
    keys.add('scan:2')
    before = _rows(led)
    for _ in range(2):
        result = step(runtime)
        assert (result['status'], result['reason'], result['lane']) == ('deferred', REFUSED, 'B'), result
    assert asked == ['scan:2', 'scan:2'] and _rows(led) == before
    return led, keys, asked


def test_the_next_source_is_scanned_while_a_refused_one_waits(runtime, refused):
    led, _, asked = _two_sources(runtime, refused)
    assert step(runtime)['status'] == 'progressed'
    assert asked == ['scan:2', 'scan:2', 'scan:1']
    # Every other unit of the patient ends, and the waiting source still counts as unfinished work.
    results = [step(runtime) for _ in range(12)]
    assert all(result['status'] != 'complete' for result in results), results
    assert results[-1]['status'] == 'deferred' and results[-1]['reason'] == 'patient_context_waiting'
    assert asked.count('scan:2') == 2
    snapshot, _, pending = readiness._pending(led.db, 1, CFG, now=runtime[1].wall)
    assert snapshot['unfinished'] is True and pending['B'] is False


def test_only_the_progress_row_records_the_wait(runtime, refused):
    led, _, _ = _two_sources(runtime, refused)
    entry, = document(led, state.PROGRESS)['cloud_waits'].values()
    assert entry[0] == 1 and entry[1] > runtime[1].wall
    assert _rows(led) == []   # neither refusal wrote a scan, a chunk or an overview


@pytest.mark.parametrize('released', ['time', 'settings', 'input'])
def test_the_wait_ends_with_time_or_when_the_settings_or_the_input_change(runtime, refused, released):
    led, keys, asked = _two_sources(runtime, refused)
    cfg = CFG
    step(runtime)
    assert asked.count('scan:2') == 2
    keys.clear()
    if released == 'time':
        runtime[1].wall += 61
    elif released == 'settings':
        cfg = {**CFG, 'synthetic_setting': 1}
    else:
        seed(led, mid=2, body='本人は合成の集合住宅へ転居しました。')
    for _ in range(6):
        step(runtime, cfg=cfg)
    assert asked.count('scan:2') == 3
    # A unit that was not refused again leaves no wait under its key.
    waits = state._valid_cloud_waits(document(led, state.PROGRESS).get('cloud_waits'))
    assert len(waits) == (0 if released == 'time' else 1)


def test_a_waiting_source_does_not_replace_the_published_overview(runtime, refused):
    led, _, _ = runtime
    seed(led, mid=1, body='本人は合成の自宅で生活しています。')
    finish(runtime)
    published = document(led)
    assert published['summary']
    seed(led, mid=2, body='本人は合成の施設へ通っています。')
    refused[0].add('scan:2')
    results = [step(runtime) for _ in range(12)]
    assert REFUSED in {result.get('reason') for result in results}
    assert all(result['status'] != 'complete' for result in results), results
    shown_id, shown, meta = state._shown_row(led.db, 1)
    assert shown_id and meta['published'] is True
    assert (shown['summary'], shown['facts_sig']) == (published['summary'], published['facts_sig'])


def test_a_refused_overview_waits_longer_each_time_and_names_its_reason(runtime, monkeypatch):
    led, clock, _ = runtime
    seed(led, mid=1, body='本人は合成の自宅で生活しています。')
    guard = sources.guard_cloud_sources

    def refuse(*args, **kwargs):
        raise ValueError('patient_context_cloud_source_unverified')
    monkeypatch.setattr(sources, 'guard_cloud_sources', refuse)
    refusals = []
    for _ in range(30):
        result = step(runtime)
        assert result['status'] != 'complete', result
        if result.get('reason') == REFUSED:
            refusals.append((clock.wall, result))
        clock.wall += 30
    assert 3 <= len(refusals) <= 8   # one every 62 s would be 14
    assert {(result['lane'], result['guard_error']) for _, result in refusals} == {
        ('A', 'patient_context_cloud_source_unverified')}
    times = [at for at, _ in refusals]
    assert times[-1] - times[-2] > times[1] - times[0]
    assert not led.artifacts(state.KIND)
    monkeypatch.setattr(sources, 'guard_cloud_sources', guard)
    clock.wall += state.SUMMARY_QUALITY_WAIT_MAX_S
    finish(runtime)
    assert document(led)['summary']


def test_waits_grow_to_their_limit_and_are_bounded():
    key, waits, spans = 'a' * 64, {}, []
    for _ in range(12):
        waits = state._next_cloud_waits(waits, key, 1000.0, refused=True)
        spans.append(waits[key][1] - 1000.0)
    assert spans[:4] == [0, 60, 120, 240] and spans[-1] == state.SUMMARY_QUALITY_WAIT_MAX_S
    assert state._next_cloud_waits(waits, key, 1000.0, refused=False) == {}
    # A day after its wait ended the count is forgotten; the stored map stays bounded.
    assert state._next_cloud_waits(waits, key, waits[key][1] + 86401, refused=True)[key][0] == 0
    many = {f'{n:064x}': [1, 2000.0 + n] for n in range(200)}
    kept = state._next_cloud_waits(many, key, 1000.0, refused=False)
    assert len(kept) == 128 and f'{199:064x}' in kept and f'{0:064x}' not in kept
    # Entries from a later clock must not crowd the next real refusal out of all 128 slots.
    future = {name: [2, 1001 + state.SUMMARY_QUALITY_WAIT_MAX_S] for name in kept}
    assert state._next_cloud_waits(future, key, 1000.0, refused=True) == {key: [0, 1000.0]}


def test_a_refused_unit_keeps_its_count_when_the_waits_are_full():
    key = 'a' * 64
    waits = {f'{n:064x}': [1, 2000.0 + n] for n in range(128)}
    for repeats in range(3):
        waits = state._next_cloud_waits(waits, key, 1000.0, refused=True)
        assert waits[key][0] == repeats and len(waits) == 128
    # Only the one that would end first made room for it.
    assert f'{0:064x}' not in waits and all(f'{n:064x}' in waits for n in range(1, 128))


def test_waits_left_by_a_later_clock_take_no_room():
    key, other, limit = 'a' * 64, 'b' * 64, state.SUMMARY_QUALITY_WAIT_MAX_S
    late = {f'{n:064x}': [3, 1000.0 + limit + 1 + n] for n in range(128)}
    waits = {**late, other: [2, 1000.0 + limit]}
    assert state._next_cloud_waits(waits, key, 1000.0, refused=True) == {
        other: [2, 1000.0 + limit], key: [0, 1000.0]}


def test_the_stored_scans_are_read_for_an_overview_wait_only(runtime, refused, monkeypatch):
    led, _, _ = _two_sources(runtime, refused)
    snapshot, progress, _ = readiness._pending(led.db, 1, CFG, now=runtime[1].wall)
    read = []
    scan_sig = state._scan_sig
    monkeypatch.setattr(state, '_scan_sig', lambda *args, **kwargs: read.append(1) or scan_sig(*args, **kwargs))
    scans, rescans, left = readiness._cloud_waits(CFG, snapshot, progress, runtime[1].wall)
    assert (len(scans), rescans, left) == (1, frozenset(), frozenset())
    assert not readiness._overview_waits(led.db, 1, CFG, snapshot, left) and not read
    unit_key = state._cloud_wait_key(state._cloud_wait_scope(CFG, snapshot), readiness._overview_wait_unit(
        snapshot, scan_sig(led.db, 1, source_keys=snapshot.get('source_scope'))))
    assert readiness._overview_waits(led.db, 1, CFG, snapshot, frozenset({unit_key})) and read


@pytest.mark.parametrize('waits', [
    {'a' * 64: [1, 10 ** 400]}, {'a' * 64: [1, -(10 ** 400)]}, {'a' * 64: [1, float('nan')]},
    {'short': [1, 1030.0]},
    None, [], {'a' * 64: None}, {'a' * 64: {'until': 1030.0}}, {'a' * 64: [-1, 1030.0]}, {'a' * 64: [True, 1030.0]}, {'a' * 64: [1, float('inf')]},
    {'a' * 64: [1]}, {'a' * 64: [1, '1030']}, {'a' * 64: [1, 1000.0 + state.SUMMARY_QUALITY_WAIT_MAX_S + 1]}])
def test_an_unreadable_wait_or_one_from_a_later_clock_holds_nothing(waits):
    valid = state._valid_cloud_waits(waits)
    assert 'short' not in valid
    assert not state._cloud_waiting(valid, 'a' * 64, 1000.0)
    assert state._cloud_waiting(state._valid_cloud_waits({'a' * 64: [1, 1030.0]}), 'a' * 64, 1000.0)
    assert state._valid_cloud_waits({'short': [1, 1030.0]}) == {}


def test_a_waiting_rescan_is_no_target_and_is_kept_apart_from_the_scan(monkeypatch):
    source = {'message_id': 2, 'source': 'message'}
    monkeypatch.setattr(readiness.context_plan, 'source_usable', lambda _source: True)
    monkeypatch.setattr(readiness.context_plan, 'source_key', lambda item: item['message_id'])
    monkeypatch.setattr(readiness.context_plan, 'source_signature', lambda item: json.dumps(item))
    monkeypatch.setattr(readiness, '_rescan_due', lambda *args, **kwargs: {'lane': 'B', 'hidden': None})
    snapshot = {'sources': [source], 'route': {}}
    pending, targets = readiness._rescan_pending(None, 1, CFG, snapshot, {})
    assert pending['B'] and set(targets) == {2}
    assert readiness._rescan_pending(None, 1, CFG, snapshot, {}, waiting=frozenset({2})) == ({'B': False, 'C': False}, {})
    assert readiness._scan_wait_unit(source, rescan=True) != readiness._scan_wait_unit(source, rescan=False)
