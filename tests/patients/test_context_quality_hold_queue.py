"""A patient whose quotation check failed or is held shows no place in the fair turn (#901).

Fully synthetic: the worker stores the verdict and the care board's own readers show the status."""
import pytest

import mcs_requests
import notify_views
import patient_context_quality_controller
import patient_context_quota as quota
import patient_context_recheck as recheck
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
from anthropic_context_testkit import CFG, cloud, runtime, step
from test_patient_context_refresh import document, seed, stamp

pytestmark = pytest.mark.usefixtures('audit_before_overview')

__all__ = ["runtime", "cloud"]


def _answer(monkeypatch, verdict, *, source):
    """Make the check of a source's audit (``source``) or of the overview answer ``verdict``."""
    original = patient_context_quality_controller._quality_step

    def quality_step(*args, **kwargs):
        if (kwargs.get('source') is not None) is source:
            return verdict, None
        return original(*args, **kwargs)

    monkeypatch.setattr(patient_context_quality_controller, '_quality_step', quality_step)


def _step_until(runtime, reason):
    for _ in range(12):
        if step(runtime).get('reason') == reason:
            return
    pytest.fail('the synthetic check did not end as ' + reason)


def _status(runtime):
    """The patient's coverage and the care board's status lines, read on the worker's settings."""
    led, clock, _ = runtime
    _, inference = readiness.context_view_read(led.db, 1, cfg=CFG)
    lines = notify_views.context_status_lines(led.db, 1, {'coverage': {'inference': inference}},
                                              now=clock.wall, next_run=True)
    assert '次の作成予定: 新しい記録があれば次の順番で作成します' in lines   # the limits never hide the place here
    return inference, any(line.startswith('順番待ち: 巡回順で前に最大') for line in lines)


def _release(runtime):
    led, clock, _ = runtime
    found = recheck.preview(led.db, 1, cfg=CFG, now=clock.wall)
    receipt = mcs_requests.apply_command(led, {
        'version': 1, 'cmd': recheck.COMMAND, 'command_id': '00000000-0000-4000-8000-000000000001',
        'actor': 'synthetic-human', 'human_confirmed': True, 'project_id': 1, 'reason': '合成の再確認',
        'preview_hash': found['preview_hash']}, cfg=CFG)
    assert receipt['outcome'] == 'applied', receipt


@pytest.mark.parametrize('verdict', ['failed', 'held'])
def test_a_refused_source_shows_no_place_until_it_is_released(runtime, cloud, monkeypatch, verdict):
    led, _, _ = runtime
    seed(led, body='本人の生活環境: 完全合成の居住記録。')
    inference, waiting = _status(runtime)
    assert waiting and inference['quality'] == {'held': 0, 'failed': 0, 'summary': None}

    _answer(monkeypatch, verdict, source=True)
    _step_until(runtime, 'source_quality_' + verdict)
    stored = document(led, state.SCAN)
    assert stored['quality_state'] == verdict and stored['quality_hold_key']
    inference, waiting = _status(runtime)
    assert not waiting
    assert inference['quality'] == {'held': 0, 'failed': 0, 'summary': None, verdict: 1}

    # A person's recheck keeps the verdict and only drops its wait: the patient is in the turn again.
    _release(runtime)
    assert document(led, state.SCAN)['quality_state'] == verdict
    inference, waiting = _status(runtime)
    assert waiting and inference['quality'] == {'held': 0, 'failed': 0, 'summary': None}


def test_a_passed_source_audit_keeps_the_place(runtime, cloud):
    led, _, _ = runtime
    seed(led, body='本人の生活環境: 完全合成の居住記録。')
    for _ in range(12):
        step(runtime)
        if (document(led, state.SCAN) or {}).get('audited'):
            break
    assert document(led, state.SCAN)['audited'] and document(led) is None
    inference, waiting = _status(runtime)
    assert waiting and inference['quality'] == {'held': 0, 'failed': 0, 'summary': None}


def test_a_failed_overview_check_shows_no_place_until_its_input_changes(runtime, cloud, monkeypatch):
    led, clock, _ = runtime
    clock.wall = stamp('2026-10-18T01:00:00')   # the interval below stays inside one workday
    seed(led, body='本人の生活環境: 完全合成の居住記録。')
    _answer(monkeypatch, 'failed', source=False)
    _step_until(runtime, 'summary_quality_failed')
    stored = document(led, state.PROGRESS)
    assert stored['quality_state'] == 'failed' and stored['quality_hold_key']
    clock.wall += quota.INTERVAL
    clock.mono += quota.INTERVAL
    inference, waiting = _status(runtime)
    assert not waiting and inference['quality'] == {'held': 0, 'failed': 0, 'summary': 'failed'}
    assert inference['status'] not in ('failed', 'quality_held')   # the status alone does not say so

    seed(led, mid=2, body='本人の生活環境: 完全合成の二件目の記録。')
    inference, waiting = _status(runtime)
    assert waiting and inference['quality']['summary'] is None


@pytest.mark.parametrize('second', [{'proof': False}, {'state': 'partial'}])
def test_a_failed_overview_check_of_part_of_the_posts_shows_no_place(runtime, cloud, monkeypatch, second):
    """A post still waiting for its extraction or its full body stays out of the overview's scope."""
    led, clock, _ = runtime
    clock.wall = stamp('2026-10-18T01:00:00')
    seed(led, body='本人の生活環境: 完全合成の居住記録。')
    seed(led, mid=2, body='本人の生活環境: 完全合成の二件目の記録。', **second)
    _answer(monkeypatch, 'failed', source=False)
    _step_until(runtime, 'summary_quality_failed')
    stored = document(led, state.PROGRESS)
    assert stored['quality_state'] == 'failed' and stored['source_scope'] == [1]
    clock.wall += quota.INTERVAL
    clock.mono += quota.INTERVAL
    inference, waiting = _status(runtime)
    assert not waiting and inference['quality'] == {'held': 0, 'failed': 0, 'summary': 'failed'}

    seed(led, mid=3, body='本人の生活環境: 完全合成の三件目の記録。')   # one the worker can scan now
    inference, waiting = _status(runtime)
    assert waiting and inference['quality']['summary'] is None


@pytest.mark.parametrize('verdict', ['held', 'unknown'])
def test_a_held_or_unknown_overview_check_shows_no_place_while_it_waits(runtime, cloud, monkeypatch, verdict):
    led, clock, _ = runtime
    clock.wall = started = stamp('2026-10-18T01:00:00')
    seed(led, body='本人の生活環境: 完全合成の居住記録。')
    _answer(monkeypatch, verdict, source=False)
    _step_until(runtime, 'summary_quality_' + verdict)

    def past_wait():
        seconds = document(led, state.PROGRESS)['quality_wait_until'] - clock.wall + 1
        clock.wall += seconds
        clock.mono += seconds

    # The same verdict repeats and its wait doubles, until the wait outlasts the generation interval.
    while clock.wall < started + quota.INTERVAL + 60:
        past_wait()
        _step_until(runtime, 'summary_quality_' + verdict)
    assert document(led, state.PROGRESS)['quality_wait_until'] > clock.wall
    inference, waiting = _status(runtime)
    assert not waiting and inference['quality'] == {'held': 0, 'failed': 0, 'summary': 'held'}

    past_wait()
    inference, waiting = _status(runtime)
    assert inference['quality']['summary'] is None
    # The status of a stored hold stays until the next check, and keeps the place hidden by itself.
    assert waiting is (verdict == 'unknown') and (inference['status'] == 'quality_held') is (verdict == 'held')
