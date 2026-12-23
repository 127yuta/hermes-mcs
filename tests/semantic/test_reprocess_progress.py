"""The inference reprocess pass keeps moving on large ledgers (synthetic only)."""
import json
import time
from types import SimpleNamespace

import pytest

import semantic_drain as drain
import semantic_policy
import semantic_reprocess
import semantic_reprocess_limits
import semantic_runtime
from semantic_testkit import _cfg, _ledger, _message, _patient

UNCAPPED = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=0)


@pytest.fixture
def store(tmp_path):
    ledger = _ledger(tmp_path)
    _patient(ledger)
    try:
        yield ledger
    finally:
        ledger.close()


def _save(store, mid, pid=1):
    store.save_messages([_message(mid, pid=pid, body=f'完全合成の記録{mid}です。')], project_id=pid)


def _stub_plan(store):
    plans = []

    class Explain:
        def execute(self, sql, params=()):
            plans.extend(row[3] for row in store.db.execute('EXPLAIN QUERY PLAN ' + sql, params))
            return store.db.execute(sql, params)

    semantic_reprocess._stub_reprocess_sql(Explain(), 32, '0' * 64)
    return plans


@pytest.mark.parametrize('analyzed', [False, True])
def test_stub_scan_reads_only_its_partial_index(store, analyzed):
    """Reading meta for every summary walks its content pages; the stub scan
    must find its rows from the partial index, with or without statistics."""
    _save(store, 1)
    if analyzed:
        store.db.execute('ANALYZE')
        store.db.commit()
    plans = _stub_plan(store)
    # COVERING on current SQLite; older planners may still read the few stub rows
    assert any(plan.startswith(('SEARCH a ', 'SCAN a ')) and 'INDEX idx_semantic_summary_stub' in plan
               for plan in plans), plans
    assert not any('idx_artifacts_kind_created' in plan or 'idx_artifacts_kind_msg' in plan
                   for plan in plans), plans


@pytest.mark.parametrize('analyzed', [False, True])
def test_stub_scan_checks_for_a_later_summary_through_the_lookup_index(store, analyzed):
    """The later-summary check reads index keys only, never the row's content pages."""
    for mid in range(1, 21):
        _save(store, mid)
    with store.db:
        store.db.executemany(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "VALUES('semantic_summary',1,?,'{}',?,0)",
            [(mid, '{"output_overlong":1}' if mid % 10 == 0 else '{}') for mid in range(1, 21)])
    if analyzed:
        store.db.execute('ANALYZE')
        store.db.commit()
    plans = _stub_plan(store)
    assert any(plan.startswith('SEARCH later ') and 'COVERING INDEX idx_artifacts_lookup' in plan
               for plan in plans), plans


class _Clock:
    def __init__(self):
        self.now = time.monotonic()

    def __call__(self):
        return self.now


@pytest.mark.parametrize('overrun', [0.0, 10.0])
def test_a_slow_priority_slice_still_moves_the_bulk_cursor(store, monkeypatch, overrun):
    """Each priority query spends all the time it is given (or more). The bulk
    walk keeps its reserved share, and a live pass moves at least one row."""
    # 300 posts keep both passes inside the seed phase (128 + 128 < 300), so the cursor never rolls over
    for mid in range(1, 301):
        _save(store, mid)
    clock = _Clock()
    monkeypatch.setattr(semantic_reprocess, 'time', SimpleNamespace(monotonic=clock, time=time.time))
    given = []

    def slow_priority(db, limit, generation, deadline=None, query=None):
        given.append(deadline)
        clock.now = deadline + overrun
        return [], 'deadline'

    monkeypatch.setattr(semantic_reprocess, '_priority_reprocess_rows', slow_priority)
    deadline = clock.now + 5.0
    report = drain.reprocess_step(store, UNCAPPED, limit=128, deadline=deadline)
    assert given and all(value < deadline for value in given)
    assert report['phase'] == 'seed' and report['priority_scan']['status'] == 'deadline'
    progress = drain._sched_state(store)['inference_reprocess']
    if overrun:
        assert report['processed'] == 1 and progress['cursor'] == 1
    else:
        assert report['processed'] == 128 and progress['cursor'] == 128
    # the next pass resumes from the recorded cursor
    clock.now = time.monotonic()
    nxt = drain.reprocess_step(store, UNCAPPED, limit=128, deadline=clock.now + 5.0)
    assert nxt['cursor'] > progress['cursor']


def _job(store, mid=1, pid=1):
    return store.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic' "
                            'AND project_id=? AND message_id=?', (pid, mid)).fetchone()


def _retire_stale_job(store, mid=1):
    """A replay-only job bound to an older generation, then retired by a human."""
    row = _job(store, mid)
    payload = json.loads(row['payload'])
    payload.update(execution_contract=1, execution_generation='f' * 64)
    with store.db:
        store.db.execute("UPDATE fetch_jobs SET payload=?,state='failed',attempts=0,next_try=0,"
                         "reason_code='semantic_retired' WHERE job_id=?",
                         (json.dumps(payload, ensure_ascii=False, sort_keys=True), row['job_id']))


def test_a_retired_job_is_never_revived_by_the_reprocess_pass(store):
    for mid in (1, 2):
        _save(store, mid)
    assert drain.reprocess_step(store, UNCAPPED, limit=8)['phase'] == 'verify'
    generation = semantic_runtime.execution_generation(semantic_policy.runtime_config(UNCAPPED)[0])
    _retire_stale_job(store, 1)
    retired = tuple(_job(store, 1))
    # neither priority query offers it, so it holds no slot on any pass
    assert semantic_reprocess._priority_reprocess_sql(store.db, 8, generation) == []
    for _ in range(4):
        drain.reprocess_step(store, UNCAPPED, limit=8)
    assert tuple(_job(store, 1)) == retired
    # the shared re-seed path refuses a replay of it as well
    with store.db:
        store.semantic_seed_tx(1, [1], {'source': 'inference_reprocess', 'notification_free': True,
                                        'inference_generation': generation},
                               _reprocess_reasons=['stale_execution_generation'])
    assert tuple(_job(store, 1)) == retired


def _idle(store):
    return drain._sched_state(store).get(semantic_reprocess_limits.IDLE_KEY)


def test_consecutive_zero_progress_passes_are_counted_for_health(store, monkeypatch):
    import health_report
    reports = iter([{'status': 'seed', 'processed': 0}, {'status': 'source_changed', 'processed': 0},
                    {'status': 'waiting', 'processed': 0}, {'status': 'seed', 'processed': 0},
                    {'status': 'seed', 'processed': 0}, {'status': 'seed', 'processed': 5}])
    monkeypatch.setattr(semantic_reprocess, '_reprocess_pass', lambda *args, **kwargs: next(reports))
    assert health_report.semantic_stall_detail(store.db, time.time())['reprocess_idle'] == {'passes': 0}

    drain.reprocess_step(store, UNCAPPED)
    first = _idle(store)
    assert first['passes'] == 1 and first['status'] == 'seed'
    drain.reprocess_step(store, UNCAPPED)
    second = _idle(store)
    assert (second['passes'], second['since'], second['status']) == (2, first['since'], 'source_changed')
    detail = health_report.semantic_stall_detail(store.db, time.time())['reprocess_idle']
    assert detail == {'passes': 2, 'since': first['since'], 'status': 'source_changed'}
    # a finished or waiting walk legitimately moves nothing and clears the count
    drain.reprocess_step(store, UNCAPPED)
    assert _idle(store) is None
    drain.reprocess_step(store, UNCAPPED)
    assert _idle(store)['passes'] == 1
    # a pass entered after its deadline was given no time and is not counted
    drain.reprocess_step(store, UNCAPPED, deadline=time.monotonic() - 1)
    assert _idle(store)['passes'] == 1
    # the next pass that moves clears it
    assert drain.reprocess_step(store, UNCAPPED)['processed'] == 5
    assert _idle(store) is None


def _scan(store, cfg=None):
    import health_report
    return health_report.semantic_stall_detail(store.db, time.time(), cfg=cfg)['reprocess_scan']


def test_health_names_a_stopped_walk_apart_from_one_that_moves_nothing(store, monkeypatch):
    import health_report
    assert _scan(store) == {'state': 'not_started', 'reason': None}
    for mid in range(1, 4):
        _save(store, mid)
    drain.reprocess_step(store, UNCAPPED, limit=2)
    assert _scan(store) == {'state': 'running', 'reason': None}
    # a full drain backlog holds the walk; the idle count alone still reads 0
    with monkeypatch.context() as patch:
        patch.setattr(semantic_reprocess_limits, 'REPROCESS_BACKLOG_MAX', 1)
        drain.reprocess_step(store, UNCAPPED, limit=2)
    detail = health_report.semantic_stall_detail(store.db, time.time())
    assert detail['reprocess_idle'] == {'passes': 0}
    assert detail['reprocess_scan'] == {'state': 'stopped', 'reason': 'reprocess_backlog'}
    # the switched-off lane is stopped whatever the last pass stored
    assert _scan(store, _cfg(mode='off')) == {'state': 'stopped', 'reason': 'off'}
    # an unread window is unknown, never "running"
    assert health_report.semantic_stall_detail(store.db, time.time(), seconds=0)['reprocess_scan'] is None


@pytest.mark.parametrize('fields,expected', [
    ({'phase': 'seed', 'cap_wait_until': 1e11}, {'state': 'stopped', 'reason': 'reprocess_cap_window'}),
    ({'phase': 'seed', 'cap_wait_until': 1.0}, {'state': 'no_progress', 'reason': 'seed'}),
    ({'phase': 'waiting', 'cap_backlog': 500}, {'state': 'stopped', 'reason': 'waiting'}),
    ({'phase': 'complete'}, {'state': 'stopped', 'reason': 'complete'}),
    ({'phase': 'verify_patients'}, {'state': 'no_progress', 'reason': 'seed'}),
    ({'phase': 'synthetic unknown'}, None),
])
def test_health_reads_the_scan_state_from_the_stored_progress(store, fields, expected):
    with drain._sched_update(store) as sched:
        sched['inference_reprocess'] = fields
        sched[semantic_reprocess_limits.IDLE_KEY] = {'passes': 2, 'since': 5.0, 'status': 'seed'}
    assert _scan(store) == expected


@pytest.mark.parametrize('loaded,phase,expected', [
    (True, 'seed', {'state': 'stopped', 'reason': 'off'}),
    # settings that were not read cannot vouch that the walk still runs
    (False, 'seed', None),
    (False, 'complete', {'state': 'stopped', 'reason': 'complete'}),
])
def test_build_health_reads_the_scan_with_the_settings_it_loaded(store, tmp_path, monkeypatch,
                                                                 loaded, phase, expected):
    import health_report
    monkeypatch.setattr(health_report, 'HEALTH_FILE', str(tmp_path / 'absent.json'))
    monkeypatch.setattr(health_report, 'attachment_free_mb', lambda path=None: 10_000)
    monkeypatch.setattr(health_report.local_backup, 'local_backup_status',
                        lambda **_: {'state': 'verified', 'newest_age_s': 50, 'observed_at': time.time()})
    with drain._sched_update(store) as sched:
        sched['inference_reprocess'] = {'phase': phase}
    cfg = _cfg(mode='off') if loaded else health_report.CONFIG_NOT_LOADED
    report = health_report.build_health(store.db, {'errors': [], 'notify': {}}, 'ok', cfg=cfg)
    assert report['semantic_jobs']['reprocess_scan'] == expected


def _finish_round(store, cfg=UNCAPPED, limit=8, passes=16):
    report = {}
    for _ in range(passes):
        report = drain.reprocess_step(store, cfg, limit=limit)
        if report.get('phase') in ('waiting', 'complete'):
            break
    return report


def test_a_retired_job_is_counted_apart_and_never_blocks_the_round(store):
    """A retired job's post is neither failed nor waiting: it is closed by a human."""
    for mid in (1, 2):
        _save(store, mid)
    assert drain.reprocess_step(store, UNCAPPED, limit=8)['phase'] == 'verify'
    _retire_stale_job(store, 1)
    report = _finish_round(store)
    assert report['phase'] in ('waiting', 'complete')
    counts = report['coverage']['counts']
    assert counts.get('retired') == 1 and 'failed' not in counts
    assert 'failed' not in report['waiting_reasons']['messages']


def test_adoption_waits_while_the_drain_holds_a_full_reprocess_backlog(store, monkeypatch):
    """The daily caps alone kept adding replays whatever the drain finished."""
    import semantic
    monkeypatch.setattr(semantic_reprocess_limits, 'REPROCESS_BACKLOG_MAX', 2)
    for mid in range(1, 7):
        _save(store, mid)
    first = drain.reprocess_step(store, UNCAPPED, limit=2)
    assert first['phase'] == 'seed' and first['cursor'] == 2
    assert _job(store, 1)['state'] == _job(store, 2)['state'] == 'pending'
    waiting = drain.reprocess_step(store, UNCAPPED, limit=2)
    assert waiting['status'] == 'cap_waiting' and waiting['processed'] == 0
    assert waiting['remaining_stages'] == ['reprocess_backlog'] and waiting['cap_backlog'] == 2
    assert waiting['cap_wait_until'] is None and _job(store, 3) is None
    cap = semantic.status_report(store, UNCAPPED)['reprocess_cap']
    assert cap['status'] == 'cap_waiting' and cap['backlog'] == 2
    # an expected wait, not a stall for health
    assert drain._sched_state(store).get(semantic_reprocess_limits.IDLE_KEY) is None
    # once the drain works the queue down, adoption resumes on the next pass
    with store.db:
        store.db.execute("UPDATE fetch_jobs SET state='done' WHERE kind='semantic'")
    resumed = drain.reprocess_step(store, UNCAPPED, limit=2)
    assert resumed['processed'] > 0 and 'cap_backlog' not in resumed
    assert _job(store, 3) is not None


def test_backlog_counts_only_runnable_projects(store):
    for mid in range(1, 5):
        _save(store, mid)
    drain.reprocess_step(store, UNCAPPED, limit=2)
    now = time.time() + 1
    assert semantic_reprocess._reprocess_backlog(store.db, now, [1]) == 2
    assert semantic_reprocess._reprocess_backlog(store.db, now, [2]) == 0
    assert semantic_reprocess._reprocess_backlog(store.db, now, []) == 0
    for control, expected in (("paused", 0), ("broken", 0), ("running", 2)):
        with store.db:
            store.db.execute("INSERT INTO artifacts(project_id,kind,content,created_at) VALUES(1,'semantic_control',?,?)",
                             (control, now))
        assert semantic_reprocess._reprocess_backlog(store.db, now, [1]) == expected
    for reason, expected in (('forbidden', 0), ('permission_denied', 0), ('access_revoked', 0), ('', 2)):
        with store.db:
            store.db.execute('UPDATE patients SET fetch_reason=? WHERE project_id=1', (reason,))
        assert semantic_reprocess._reprocess_backlog(store.db, now, [1]) == expected
        assert semantic_reprocess._reprocess_backlog(store.db, now) == expected


@pytest.mark.parametrize('was_arrival', [False, True])
def test_legacy_quiet_jobs_the_drain_never_selects_do_not_fill_the_backlog(store, monkeypatch, was_arrival):
    """Only the bulk walk re-seeds a legacy notification-free job; counting it
    as backlog would stop that walk for good."""
    from inference_version import LEGACY_VERSION, VERSION_KEY
    monkeypatch.setattr(semantic_reprocess_limits, 'REPROCESS_BACKLOG_MAX', 2)
    for mid in range(1, 7):
        _save(store, mid)
    drain.reprocess_step(store, UNCAPPED, limit=2)
    for mid in (1, 2):
        row = _job(store, mid)
        payload = json.loads(row['payload'])
        payload[VERSION_KEY] = LEGACY_VERSION
        if was_arrival:
            payload['eligible'] = True  # a quiet re-seed keeps the old priority flag
        else:
            payload.pop('eligible', None)
        with store.db:
            store.db.execute("UPDATE fetch_jobs SET payload=? WHERE job_id=?",
                             (json.dumps(payload, ensure_ascii=False, sort_keys=True), row['job_id']))
    assert semantic_reprocess._reprocess_backlog(store.db, time.time() + 1) == 0
    resumed = drain.reprocess_step(store, UNCAPPED, limit=2)
    assert 'cap_backlog' not in resumed and resumed['processed'] > 0


@pytest.mark.parametrize('body_state', ['full', 'deleted'])
def test_returning_to_an_earlier_model_finishes_the_waiting_jobs(store, monkeypatch, body_state):
    """Model A -> B -> A: the jobs seeded for B were held due for good, and a
    backlog's worth of them stopped the bulk walk."""
    import semantic_transport
    from semantic_testkit import _FakeJev, _llm
    model, calls, judge = ['synthetic-a'], [], _FakeJev()
    monkeypatch.setattr(semantic_transport, 'llm_conf',
                        lambda cfg=None: ('http://127.0.0.1:9/v1/chat/completions', model[0]))

    def llm(prompt, *args, **kwargs):
        calls.append(prompt)
        return _llm(prompt)

    def drained():
        result = {'errors': []}
        drain.run_due(store, UNCAPPED, result, time.monotonic() + 900, jev_client=judge, llm_fn=llm)
        assert result['errors'] == []
        return {_job(store, mid)['state'] for mid in range(1, 5)}

    store.save_messages([_message(mid) for mid in range(1, 5)], project_id=1)  # _llm quotes this body
    drain.reprocess_step(store, UNCAPPED, limit=8)
    assert drained() == {'done'} and calls
    used = len(calls), len(judge.calls)
    model[0] = 'synthetic-b'
    for _ in range(3):
        drain.reprocess_step(store, UNCAPPED, limit=8)
    assert {_job(store, mid)['state'] for mid in range(1, 5)} == {'pending'}
    model[0] = 'synthetic-a'
    with store.db:
        store.db.execute('UPDATE messages SET body_state=?', (body_state,))
    monkeypatch.setattr(semantic_reprocess_limits, 'REPROCESS_BACKLOG_MAX', 2)
    assert drained() == {'done'}
    # model A's stored results are reused, not generated again
    assert (len(calls), len(judge.calls)) == used
    assert semantic_reprocess._reprocess_backlog(store.db, time.time() + 1) == 0
    assert 'cap_backlog' not in drain.reprocess_step(store, UNCAPPED, limit=2)


def test_only_a_real_legacy_arrival_remains_selectable_before_its_upgrade(store):
    from inference_version import LEGACY_VERSION, VERSION_KEY
    from semantic_due_selection import selectable_version_sql
    for mid in (1, 2):
        _save(store, mid)
    drain.reprocess_step(store, UNCAPPED, limit=2)
    for mid in (1, 2):
        row = _job(store, mid)
        payload = json.loads(row['payload'])
        payload.update({VERSION_KEY: LEGACY_VERSION, 'eligible': True})
        if mid == 2:
            payload.pop('notification_free')
            payload.pop('reprocess_only')
        with store.db:
            store.db.execute("UPDATE fetch_jobs SET payload=? WHERE job_id=?",
                             (json.dumps(payload), row['job_id']))
    rows = store.db.execute("SELECT message_id FROM fetch_jobs WHERE kind='semantic' AND "
                            + selectable_version_sql()).fetchall()
    assert [r[0] for r in rows] == [2]


def _stale_done(store, mid):
    """A finished job bound to a foreign execution generation (synthetic)."""
    row = _job(store, mid)
    payload = json.loads(row['payload'])
    payload.update(execution_contract=1, execution_generation='f' * 64)
    with store.db:
        store.db.execute("UPDATE fetch_jobs SET payload=?,state='done' WHERE job_id=?",
                         (json.dumps(payload, ensure_ascii=False, sort_keys=True), row['job_id']))


@pytest.mark.parametrize('more', [False, True])
def test_priority_adoption_using_the_last_slot_is_not_deferred_a_second_time(store, more):
    _save(store, 1)
    drain.reprocess_step(store, UNCAPPED, limit=8)
    _stale_done(store, 1)
    if more:
        _save(store, 2)
    with drain._sched_update(store) as sched:
        sched.pop('inference_reprocess')
    cfg = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=1)
    report = drain.reprocess_step(store, cfg, limit=8)
    assert report['priority_processed'] == report['cap_total'] == 1
    assert _job(store, 1)['state'] == 'pending'
    if more:
        assert report['cap_resume_filter'] == {'1': 2} and report['status'] == 'cap_waiting'
        assert _job(store, 2) is None
    else:
        assert 'cap_resume_filter' not in report and report['cap_wait_until'] is None
        assert report['phase'] == report['status'] == 'verify'


def test_a_full_backlog_holds_only_the_bulk_walk(store, monkeypatch):
    """Archived patients' replays filling the drain must not hold back the
    active patients' recent posts; the caps still apply to them."""
    for mid in range(1, 7):
        _save(store, mid)
    assert drain.reprocess_step(store, UNCAPPED, limit=128)['phase'] == 'verify'
    monkeypatch.setattr(semantic_reprocess_limits, 'REPROCESS_BACKLOG_MAX', 2)
    _stale_done(store, 6)   # jobs 1-5 stay pending: a full backlog
    report = drain.reprocess_step(store, UNCAPPED, limit=4)
    assert report['status'] == 'cap_waiting' and report['cap_backlog'] == 2
    assert report['remaining_stages'] == ['reprocess_backlog']
    assert report['priority_processed'] == 1 and report['processed'] == 1
    assert _job(store, 6)['state'] == 'pending'
    # the bulk walk waits at its cursor and its phase
    assert report['phase'] == 'verify' and report['cursor'] == 0
    assert _idle(store) is None
    # a patient already at its daily cap is not adopted while the backlog is full
    _stale_done(store, 5)
    capped = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=1)
    report = drain.reprocess_step(store, capped, limit=4)
    assert report['status'] == 'cap_waiting' and report['processed'] == 0
    assert _job(store, 5)['state'] == 'done'


@pytest.mark.parametrize('cap', ['patient', 'global', 'older_bookmark'])
def test_verification_resumes_new_work_after_midnight_without_reporting_a_stall(store, monkeypatch, cap):
    """A job can become stale after seeding has consumed the day's allowance."""
    now = time.time()
    midnight = semantic_reprocess._reprocess_next_day(now)
    monkeypatch.setattr(time, 'time', lambda: now)
    cfg = _cfg(loop_mode='off', reprocess_daily_job_limit=2 if cap == 'global' else 0,
               reprocess_patient_daily_limit=0 if cap == 'global' else 2)
    for mid in (1, 2):
        _save(store, mid)
    assert drain.reprocess_step(store, cfg, limit=8)['phase'] == 'verify'
    if cap == 'older_bookmark':
        assert _finish_round(store, cfg)['phase'] == 'waiting'
        with drain._sched_update(store) as sched:
            progress = sched['inference_reprocess']
            progress['coverage']['counts'] = {'pending': 1, 'cap_deferred': 1}
    _stale_done(store, 1)
    for _ in range(2):
        wait = drain.reprocess_step(store, cfg, limit=8)
        assert wait['status'] == 'cap_waiting' and wait['cap_wait_until'] == midnight
        assert wait['remaining_stages'] == ['reprocess_cap_window']
        assert wait['cap_total'] == 2 and _job(store, 1)['state'] == 'done'
        if cap != 'global':
            assert wait['cap_resume_filter'] == {'1': 1}
        assert _idle(store) is None
    now = midnight
    resumed = drain.reprocess_step(store, cfg, limit=8)
    assert resumed['cap_total'] == 1 and _job(store, 1)['state'] == 'pending'
    assert 'cap_resume_filter' not in resumed
    assert 'cap_deferred' not in _finish_round(store, cfg)['coverage']['counts']


def test_patient_cap_resumes_only_deferred_patients_from_their_own_posts(store, monkeypatch):
    """No list of deferred post IDs: one position per patient, and the walk back
    reads only those patients, so nobody else is evaluated twice."""
    from datetime import datetime
    from site_time import JST
    _patient(store, 2)
    for mid, pid in ((1, 1), (2, 1), (3, 2), (4, 1), (5, 2)):
        _save(store, mid, pid)
    clock = [datetime(2026, 12, 1, 12, tzinfo=JST).timestamp()]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    cfg = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=1)
    first = drain.reprocess_step(store, cfg, limit=10)
    assert 'cap_deferred_ids' not in first and first['counts']['cap_deferred'] == 3
    assert first['cap_resume_filter'] == {'1': 2, '2': 5} and first['cap_resume'] == {}
    assert first['cursor'] == first['seed_cursor'] == 1 and first['cap_wait_until'] is not None
    assert drain.reprocess_step(store, cfg, limit=10)['status'] == 'cap_waiting'

    evaluated = []
    plan = semantic_reprocess._reprocess_row_plan

    def spy(ledger, row, *args, **kwargs):
        evaluated.append(row['message_id'])
        return plan(ledger, row, *args, **kwargs)

    monkeypatch.setattr(semantic_reprocess, '_reprocess_row_plan', spy)
    clock[0] = datetime(2026, 12, 2, 9, tzinfo=JST).timestamp()
    second = drain.reprocess_step(store, cfg, limit=10)
    # post 3 was walked yesterday and is not read again; post 4 waits for patient 1 once more
    assert evaluated == [2, 5]
    assert _job(store, 2) is not None and _job(store, 5, 2) is not None and _job(store, 4) is None
    assert second['cap_resume_filter'] == {'1': 4}
    clock[0] = datetime(2026, 12, 3, 9, tzinfo=JST).timestamp()
    third = drain.reprocess_step(store, cfg, limit=10)
    assert _job(store, 4) is not None and third['phase'] == 'verify'
    assert 'cap_resume_filter' not in third and third['cap_resume'] == {}


def test_a_deferred_id_list_from_an_earlier_version_is_resumed_once(store):
    for mid in (1, 2, 3):
        _save(store, mid)
    cfg = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=0)
    assert drain.reprocess_step(store, cfg, limit=1)['cursor'] == 1
    with drain._sched_update(store) as sched:
        sched['inference_reprocess'].update(cursor=3, seed_cursor=3, cap_deferred_ids=[2, 3])
    report = drain.reprocess_step(store, cfg, limit=10)
    assert 'cap_deferred_ids' not in report and report['phase'] == 'verify'
    assert report['counts'] == {} and _job(store, 2) is not None and _job(store, 3) is not None


def _make_stale(store, mid, pid=1):
    """The job of a post, bound to an older interpretation (replay candidate)."""
    row = _job(store, mid, pid)
    payload = json.loads(row['payload'])
    payload.update(execution_contract=1, execution_generation='f' * 64)
    with store.db:
        store.db.execute('UPDATE fetch_jobs SET payload=? WHERE job_id=?',
                         (json.dumps(payload, ensure_ascii=False, sort_keys=True), row['job_id']))


def _generation():
    return semantic_runtime.execution_generation(semantic_policy.runtime_config(UNCAPPED)[0])


def test_priority_read_bounds_each_patient_and_skips_capped_ones(store):
    _patient(store, 2)
    posts = [(mid, 1) for mid in range(1, 9)] + [(9, 2), (10, 2)]
    for mid, pid in posts:
        _save(store, mid, pid)
    _finish_round(store)
    for mid, pid in posts:
        _make_stale(store, mid, pid)
    rows = semantic_reprocess._priority_reprocess_sql(store.db, 16, _generation())
    by_patient = {}
    for row in rows:
        by_patient.setdefault(row['project_id'], []).append(row['message_id'])
    assert by_patient == {1: [8, 7, 6, 5], 2: [10, 9]}
    # IDs only: bodies are read for the rows a pass plans
    assert 'body_text' not in rows[0].keys()
    rows = semantic_reprocess._priority_reprocess_sql(store.db, 16, _generation(), exclude=[2])
    assert {row['project_id'] for row in rows} == {1}


def test_a_pass_leaves_patients_at_their_cap_out_of_the_priority_read(store, monkeypatch):
    """Patient 1 (lower ID, same activity) comes first; once it reaches its cap
    the next pass reads patient 2 instead of the same rows again."""
    _patient(store, 2)
    posts = ((1, 1), (2, 1), (3, 2))
    for mid, pid in posts:
        _save(store, mid, pid)
    assert drain.reprocess_step(store, UNCAPPED, limit=8)['phase'] == 'verify'
    for mid, pid in posts:
        _make_stale(store, mid, pid)
    # the uncapped pass above already counted today's adoptions; start the capped passes on fresh daily counters
    sched = drain._sched_state(store)
    sched['inference_reprocess'].update(cap_day=None, cap_total=0, cap_patients={})
    drain._sched_write(store, sched)
    cfg = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=1)
    excluded = []
    sql = semantic_reprocess._priority_reprocess_sql

    def spy(db, limit, generation, *, exclude=(), now=None, project_ids=None):
        excluded.append(list(exclude))
        return sql(db, limit, generation, exclude=exclude, now=now, project_ids=project_ids)

    monkeypatch.setattr(semantic_reprocess, '_priority_reprocess_sql', spy)
    first = drain.reprocess_step(store, cfg, limit=4)
    assert excluded[-1] == [] and first['priority_processed'] == 1
    assert first['cap_patients'] == {1: 1}
    second = drain.reprocess_step(store, cfg, limit=4)
    assert excluded[-1] == [1] and second['priority_processed'] == 1
    assert json.loads(_job(store, 3, 2)['payload'])['execution_generation'] == _generation()


@pytest.mark.parametrize('block', ['permission', 'scope', 'paused', 'invalid_control'])
def test_unavailable_project_cannot_keep_the_only_priority_slot(store, monkeypatch, block):
    _patient(store, 2)
    _save(store, 3)
    for mid in (1, 2):
        _save(store, mid, 2)
    drain.reprocess_step(store, UNCAPPED, limit=8)
    _make_stale(store, 3)
    _make_stale(store, 1, 2)
    with store.db:
        if block == 'permission':
            store.db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1")
        elif block in ('paused', 'invalid_control'):
            store.db.execute("INSERT INTO artifacts(kind,project_id,content,created_at) VALUES('semantic_control',1,?,0)",
                             ('paused' if block == 'paused' else 'broken',))
        for mid, pid in ((3, 1), (1, 2)):
            store.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                             "VALUES('semantic_summary',?,?,'{}',?,0)", (pid, mid, '{"output_overlong":1}'))
    scope = [2] if block == 'scope' else None
    for query in (semantic_reprocess._priority_reprocess_sql, semantic_reprocess._stub_reprocess_sql):
        assert [row['message_id'] for row in query(store.db, 1, _generation(), project_ids=scope)] == [1]
        assert not query(store.db, 1, _generation(), project_ids=[])
    monkeypatch.setattr(semantic_reprocess_limits, 'REPROCESS_BACKLOG_MAX', 1)
    cfg = _cfg(loop_mode='off', project_ids=scope, reprocess_daily_job_limit=0, reprocess_patient_daily_limit=0)
    blocked = tuple(_job(store, 3))
    report = drain.reprocess_step(store, cfg, limit=2)
    assert report['cap_backlog'] == 1 and report['priority_processed'] == 1
    assert tuple(_job(store, 3)) == blocked
    assert json.loads(_job(store, 1, 2)['payload'])['execution_generation'] == semantic_runtime.execution_generation(
        semantic_policy.runtime_config(cfg)[0])


def test_priority_read_finds_thread_jobs_through_the_thread_index(store):
    """Matching each job's thread against every post of the patient took about
    3 s on a production ledger; the join must use the thread expression."""
    _save(store, 1)
    captured = {}

    class Capture:
        def execute(self, sql, params=()):
            captured.update(sql=sql, params=params)
            return store.db.execute(sql, params)

    semantic_reprocess._priority_reprocess_sql(Capture(), 8, '0' * 64)
    plans = [row[3] for row in store.db.execute('EXPLAIN QUERY PLAN ' + captured['sql'], captured['params'])]
    # never one lookup of all the patient's posts per job (on either index)
    assert not any(plan.startswith('SEARCH m ') and plan.endswith('(project_id=?)') for plan in plans), plans


def test_priority_read_takes_only_posts_inside_the_semantic_qc_window(store):
    import semantic_qc
    _save(store, 1)
    _finish_round(store)
    _make_stale(store, 1)
    now = time.time()
    assert [row['message_id'] for row in
            semantic_reprocess._priority_reprocess_sql(store.db, 8, _generation(), now=now)] == [1]
    later = now + semantic_qc.QC_REALTIME_MAX_AGE_S + 86400
    assert semantic_reprocess._priority_reprocess_sql(store.db, 8, _generation(), now=later) == []
