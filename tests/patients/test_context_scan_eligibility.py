"""Acceptance of the scan's reach past waiting patients (issue #895).

In a fully local operation the scan must spend its units on patients it can
advance: patients whose extraction is still open, or whose lanes are not due,
are cheap skips in the rotation — they never consume the selected unit, the
scan resumes past them after its candidate limit, and it does not fixate on
one processable patient while others wait.
"""

import patient_context_refresh_selection as refresh_selection
import patient_context_refresh_state

from test_patient_context_refresh import CFG, document, runtime as runtime, seed, step

# The issue's operation: no cloud, the local model alone.
LOCAL_CFG = dict(CFG)
LOCAL_CFG['cloud_llm'] = {'mode': 'off', 'provider': 'anthropic', 'model': 'synthetic-cloud'}

OLD_POST = '2026-10-17T21:00:00+09:00'
NEW_POST = '2026-10-17T22:30:00+09:00'


def _attempted(led, pid):
    progress = document(led, patient_context_refresh_state.PROGRESS, pid=pid)
    return progress is not None and progress.get('last_attempt_unit') is not None


def test_extraction_waiting_patients_do_not_consume_the_unit(runtime):
    led, _, _ = runtime
    # The processable patient is ordered last: the oldest posts and the highest project_id.
    seed(led, mid=7, pid=7, posted_at=OLD_POST)
    # Six patients with newer posts whose extraction never finished: the activity turns
    # meet them first, as in the operation where extraction lags behind new posts.
    for pid in range(1, 7):
        seed(led, mid=pid, pid=pid, proof=False, posted_at=NEW_POST)
    result = step(runtime, cfg=LOCAL_CFG)
    assert result['status'] == 'progressed'
    assert result['scanned'] == 7
    assert result['wait_no_eligible_sources'] == 6
    assert result['done'] > 0
    assert _attempted(led, 7)


def test_the_scan_resumes_past_waiting_patients_after_its_limit(runtime, monkeypatch):
    led, _, _ = runtime
    monkeypatch.setattr(refresh_selection, '_CANDIDATE_LIMIT', 3)
    seed(led, mid=7, pid=7, posted_at=OLD_POST)
    for pid in range(1, 7):
        seed(led, mid=pid, pid=pid, proof=False, posted_at=NEW_POST)
    # Each exhausted pass scans fresh patients: the bookmark resumes instead of
    # re-scanning the same waiting patients forever.
    first, second = step(runtime, cfg=LOCAL_CFG), step(runtime, cfg=LOCAL_CFG)
    assert first['scanned'] == 3 and first['wait_no_eligible_sources'] == 3
    assert second['scanned'] == 3 and second['wait_no_eligible_sources'] == 3
    assert first['done'] == 0 and second['done'] == 0
    for _ in range(4):
        if step(runtime, cfg=LOCAL_CFG)['done'] > 0:
            break
    assert _attempted(led, 7)


def test_selection_rotates_over_processable_patients(runtime):
    led, _, _ = runtime
    for pid in (7, 8, 9):
        seed(led, mid=pid, pid=pid, posted_at=OLD_POST)
    for pid in range(1, 7):
        seed(led, mid=pid, pid=pid, proof=False, posted_at=NEW_POST)
    selected = {}
    for pass_index in range(12):
        step(runtime, cfg=LOCAL_CFG)
        for pid in (7, 8, 9):
            if pid not in selected and _attempted(led, pid):
                selected[pid] = pass_index
        if len(selected) == 3:
            break
    assert len(selected) == 3, f"the scan fixated on part of the processable patients: {selected}"


def test_lane_satisfied_patients_do_not_block_a_processable_patient(runtime, monkeypatch):
    led, _, _ = runtime
    # Six patients brought to completion: their lanes are satisfied and nothing is due.
    for pid in range(1, 7):
        seed(led, mid=pid, pid=pid)
    for _ in range(400):
        if step(runtime, cfg=LOCAL_CFG)['status'] == 'complete':
            break
    else:
        raise AssertionError('warmup did not finish')
    # The default candidate limit of 64 exceeds the roster here, so every pass would
    # reach the processable patient even if the satisfied lanes consumed the budget.
    # A small limit makes starvation observable: consuming patients end the scan
    # before it reaches the processable one.
    monkeypatch.setattr(refresh_selection, '_CANDIDATE_LIMIT', 2)
    seed(led, mid=7, pid=7, posted_at='2026-10-17T20:00:00+09:00')
    # Waiting on satisfied lanes never consumes the unit: the processable patient is
    # selected at once, wherever the rotation restarts after the completed cycle.
    for pass_index in range(3):
        step(runtime, cfg=LOCAL_CFG)
        if _attempted(led, 7):
            break
    assert _attempted(led, 7), 'a processable patient waited behind lane-satisfied patients'


def test_mixed_waiting_patients_never_block_a_processable_patient(runtime, monkeypatch):
    led, _, _ = runtime
    # Time-waiting: three patients brought to completion have satisfied lanes.
    for pid in range(1, 4):
        seed(led, mid=pid, pid=pid)
    for _ in range(400):
        if step(runtime, cfg=LOCAL_CFG)['status'] == 'complete':
            break
    else:
        raise AssertionError('warmup did not finish')
    # Extraction-waiting: three more patients with newer posts whose extraction is open.
    for pid in range(4, 7):
        seed(led, mid=pid, pid=pid, proof=False, posted_at=NEW_POST)
    # A small limit makes starvation observable: if either waiting kind consumed the
    # budget, the mixture ahead would end the scan before it reaches the processable
    # patient. Free skips compose: whichever kind the rotation meets, the scan passes
    # over it and still selects the one patient it can advance.
    monkeypatch.setattr(refresh_selection, '_CANDIDATE_LIMIT', 2)
    seed(led, mid=7, pid=7, posted_at='2026-10-17T20:00:00+09:00')
    for pass_index in range(3):
        step(runtime, cfg=LOCAL_CFG)
        if _attempted(led, 7):
            break
    assert _attempted(led, 7), 'a processable patient waited behind a mixture of waiting patients'
