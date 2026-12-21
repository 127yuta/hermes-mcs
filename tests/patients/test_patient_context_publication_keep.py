"""Synthetic: an unfinished new overview never replaces the published one at save time (issue #850).

The worker's lane scopes route around incomplete scans upstream (a source whose scan is not
publishable stays out of the summary scope), so a scan-caused unpublished save is not reachable
by pinning lanes in the synthetic worker. These tests drive the save decision itself —
``patient_context_refresh_save._save_overview`` — over real fixture state, and one end-to-end
test pins the upstream invariant: while an added scan is pending nothing replaces the published row.
"""
import copy
import json
from types import SimpleNamespace

import patient_context_quality_receipts
import patient_context_quota
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_schedule
from test_patient_context_refresh import CFG, finish, runtime as runtime, seed, step

__all__ = ['runtime']

FIRST = '生活環境: 合成の住居は階段のみ。'
SECOND = '生活環境: 合成の家族が週末に訪問。'


def _published(runtime):
    """A patient with two scanned sources and a published overview."""
    led, _, _ = runtime
    seed(led, body=FIRST)
    seed(led, 2, body=SECOND)
    finish(runtime)
    published_id, doc, meta = state._shown_row(led.db, 1)
    assert meta['published'] is True
    return led, published_id, doc, meta


def _unit(led, cfg, doc, meta, **overrides):
    """A lane-A save unit crafted over the fixture's real snapshot, result and meta."""
    unit = SimpleNamespace(
        ledger=led, cfg=cfg, pid=1,
        snapshot=sources._snapshot(led.db, 1, cfg, hydrate=False),
        result=copy.deepcopy(doc), progress={},
        frozen_scan_sig=state._scan_sig(led.db, 1),
        meta={key: value for key, value in meta.items() if key != 'published'},
        quality_identity=None, summary_input_key=None, quality_required=False,
        quality_skipped=False, source_keys=None, generation_plan={})
    for key, value in overrides.items():
        setattr(unit, key, value)
    return unit


def _save(led, unit):
    led.db.execute('BEGIN IMMEDIATE')
    try:
        save._save_overview(unit)
        led.db.commit()
    except BaseException:
        led.db.rollback()
        raise


def _rows(led):
    return state._overview_rows(led.db, 1)


def _rewrite_scan(led, mid, **changes):
    row = led.db.execute('SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 AND message_id=?',
                         (state.SCAN, mid)).fetchone()
    assert row is not None
    doc = json.loads(row['content'])
    doc.update(changes)
    with led.db:
        led.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(doc), row['artifact_id']))


def _record_summary_failure(led, clock, input_key):
    """A recorded quality failure of one summary input, as test_patient_summary_quality does."""
    identity = {'input_key': input_key, 'candidate_key': 'b' * 64,
                'failure_key': 'c' * 64, 'audit_key': 'd' * 64, 'fact_ids': ['e' * 64]}
    claim = patient_context_quality_receipts._quality_claim(led, 1, input_key, clock.mono + 60, lambda *_: True)
    assert claim is not None
    patient_context_quality_receipts._quality_store_answers(
        led, 1, identity, claim, {'e' * 64: {'choice': 'important_missing', 'confidence': 1.0}},
        lambda *_: True, 0.9, set())
    patient_context_quality_receipts._quality_release(led, 1, input_key, claim)


def test_an_incomplete_scan_keeps_the_published_overview(runtime):
    """One source's scan never completed: the regenerated overview is not published, and the
    published row is kept beside it instead of being replaced."""
    led, published_id, doc, meta = _published(runtime)
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=1 AND message_id=2', (state.SCAN,))
    _save(led, _unit(led, CFG, doc, meta))
    rows = _rows(led)
    assert len(rows) == 2
    newest_id, _, newest_meta = rows[0]
    assert newest_meta.get('published') is not True and newest_meta.get('publication_requested') is True
    assert rows[1][0] == published_id and rows[1][2].get('published') is True
    assert state._shown_row(led.db, 1)[0] == published_id


def test_repeated_unfinished_saves_keep_only_the_one_published_row(runtime):
    """Unfinished overviews replace each other; only the one published row is ever kept."""
    led, published_id, doc, meta = _published(runtime)
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=1 AND message_id=2', (state.SCAN,))
    _save(led, _unit(led, CFG, doc, meta))
    _save(led, _unit(led, CFG, doc, meta))
    rows = _rows(led)
    assert len(rows) == 2 and rows[0][2].get('published') is not True
    assert rows[1][0] == published_id and rows[1][2].get('published') is True
    assert state._shown_row(led.db, 1)[0] == published_id


def test_a_settled_scan_failure_still_publishes(runtime):
    """Control: a failed scan is a publishable gap, so the overview is published as before and
    replaces the older row by itself."""
    led, published_id, doc, meta = _published(runtime)
    _rewrite_scan(led, 2, complete=False, failure='patient_context_invalid_items', attempts=1)
    _save(led, _unit(led, CFG, doc, meta))
    rows = _rows(led)
    assert len(rows) == 1 and rows[0][2].get('published') is True
    assert rows[0][0] != published_id


def test_a_quality_wait_keeps_the_published_overview_as_before(runtime):
    """The quality path is unchanged: an overview waiting for its check is kept as before."""
    led, published_id, doc, meta = _published(runtime)
    _save(led, _unit(led, CFG, doc, meta, quality_required=True))
    rows = _rows(led)
    assert len(rows) == 2 and rows[0][2].get('published') is not True
    assert rows[1][0] == published_id and rows[1][2].get('published') is True


def test_a_quality_refusal_of_the_same_input_replaces_as_before(runtime):
    """The quality path is not loosened: a recorded quality failure of the same input keeps the
    newer overview out of publication, and then the published row is replaced as before."""
    led, clock, _ = runtime
    led, published_id, doc, meta = _published(runtime)
    input_key = 'a' * 64
    _record_summary_failure(led, clock, input_key)
    _save(led, _unit(led, CFG, doc, meta, summary_input_key=input_key))
    rows = _rows(led)
    assert len(rows) == 1 and rows[0][2].get('published') is not True
    assert rows[0][0] != published_id


def test_publication_off_never_keeps_an_overview(runtime):
    """An overview saved while publication is switched off is never published, so nothing may
    sit behind a kept row."""
    led, published_id, doc, meta = _published(runtime)
    off = {'extract': {'patient_context': {'enabled': True, 'publication': False}},
           'semantic': CFG['semantic']}
    _save(led, _unit(led, off, doc, meta))
    rows = _rows(led)
    assert len(rows) == 1 and rows[0][2].get('published') is not True
    assert rows[0][0] != published_id


def test_a_pending_scan_never_replaces_the_published_overview(runtime, monkeypatch):
    """End to end: while the added source's scan cannot run, no unpublished overview appears
    and the published row stays the shown one at every step."""
    led, clock, _ = runtime
    led, published_id, doc, meta = _published(runtime)
    rotate = patient_context_schedule.lane_rotation

    def without_lane_b(best, bookmark):
        return rotate({lane: unit for lane, unit in best.items() if lane != 'B'}, bookmark)

    monkeypatch.setattr(patient_context_schedule, 'lane_rotation', without_lane_b)
    seed(led, 3, body='生活環境: 合成の別の訪問記録。')
    led.db.execute('UPDATE messages SET first_seen=? WHERE message_id=3', (clock.wall,))
    led.db.commit()
    clock.wall += patient_context_quota.INTERVAL + 60
    for _ in range(20):
        step(runtime)
        rows = _rows(led)
        # Upstream of the save, the lane-A scope excludes the source whose scan is pending:
        # either nothing new is written, or whatever is written never takes the published row away.
        assert rows[0][2].get('published') is True or (
            len(rows) == 2 and rows[1][0] == published_id and rows[1][2].get('published') is True), rows
        assert state._shown_row(led.db, 1)[2].get('published') is True
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None
