"""Synthetic diagnosis-bound retries use existing receipts and safety checks."""
import json
import sqlite3
import sys
import time
import uuid

import pytest

import cloud_cli
import job_cli
import job_diagnostics
import mcs_cli
import mcs_requests
import mcs_util
from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_util import payload_hash


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path
    (root / 'data').mkdir()
    ledger = Ledger(str(root / 'data/ledger.db'))
    ledger.ensure_patient(1)
    ledger.db.execute("INSERT INTO messages(message_id,project_id,body_text,body_state) VALUES(42,1,'synthetic-private','full')")
    payload = {VERSION_KEY: CURRENT_VERSION, 'generation': 'g1', 'targets': [42]}
    job = ledger.job_add('semantic', 1, 42, payload=payload)
    ledger.db.execute("UPDATE fetch_jobs SET state='failed',attempts=6 WHERE job_id=?", (job,))
    ledger.db.commit()
    cfg = {'mcs_login_id': 'synthetic', 'notify_target': 'slack:#synthetic',
           'semantic': {'mode': 'assist', 'project_ids': [1]}}
    monkeypatch.setattr(mcs_util, 'HOME', str(root))
    monkeypatch.setattr(mcs_util, 'load_config_checked', lambda: cfg)
    yield ledger, job, payload, cfg
    ledger.close()


def request(world):
    ledger, job, payload, cfg = world
    ledger.db.execute('BEGIN')
    report = job_diagnostics.diagnose_job(ledger.db, cfg, job)
    ledger.db.rollback()
    return {'version': 1, 'cmd': 'ops.retry', 'command_id': str(uuid.uuid4()),
            'actor': 'synthetic-operator', 'human_confirmed': True, 'project_id': 1,
            'job_id': job, 'expected_payload_hash': payload_hash(payload),
            'diagnosis_hash': report['diagnosis_hash'], 'remediation': report['remediation_code'],
            'additional_attempts': 1, 'reason': 'synthetic investigation and corrective action'}


@pytest.mark.parametrize("witness", ["restored", "corrupt", "journal"])
def test_retry_restore_hold_precedes_writer_under_the_lock(world, monkeypatch, witness):
    from pathlib import Path
    import ledger as ledger_module
    import notify_spool
    import update_journal
    import writer_lock

    ledger, _, _, _ = world
    req = request(world)
    data = Path(mcs_util.HOME) / "data"
    if witness == "journal":
        state = update_journal.default_state()
        state["applying"] = {"restore_incomplete": True}
        (data / "update_state.json").write_text(json.dumps(state))
    else:
        (data / "restore_pending.json").write_text("{invalid" if witness == "corrupt" else
            json.dumps({"by": "mcs_recover", "phase": "restored"}))
    before = ledger.db.total_changes
    gate = notify_spool.restore_writer_hold
    observed = []

    def locked_gate(destination):
        assert writer_lock.acquire_run_lock(str(data / "run.lock")) is None
        observed.append(True)
        return gate(destination)

    monkeypatch.setattr(notify_spool, "restore_writer_hold", locked_gate)
    monkeypatch.setattr(ledger_module, "Ledger", lambda *a, **k: pytest.fail("restore-held retry opened a writer"))
    assert job_cli.main(_retry_args(req)) == 1
    assert observed == [True] and ledger.db.total_changes == before


def test_retry_unknown_reason_after_human_investigation_preserves_history_and_receipt(world):
    ledger, job, payload, cfg = world
    req = request(world)
    first = mcs_requests.apply_command(ledger, req, cfg=cfg)
    assert first['outcome'] == 'applied'
    assert mcs_requests.apply_command(ledger, req, cfg=cfg) == first
    row = ledger.db.execute('SELECT state,attempts,payload FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert row['state'] == 'pending' and row['attempts'] == 6
    actual = json.loads(row['payload'])
    assert actual['generation'] == payload['generation'] and actual['manual_attempt_limit'] == 7


@pytest.mark.parametrize('change,error', [('source', 'diagnosis_changed'), ('scope', 'diagnosis_changed'),
                                          ('remediation', 'remediation_mismatch')])
def test_retry_rechecks_diagnosis_in_receipt_transaction(world, change, error):
    ledger, job, payload, cfg = world
    req = request(world)
    if change == 'source':
        ledger.db.execute("UPDATE messages SET body_text='synthetic-changed' WHERE message_id=42")
        ledger.db.commit()
    elif change == 'scope':
        cfg['semantic']['project_ids'] = [2]
    else:
        req['remediation'] = 'budget'
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == error
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'failed'


def test_retry_validation_requires_human_reason_and_paired_fields(world):
    req = request(world)
    for changes in ({'human_confirmed': False}, {'reason': ''}, {'diagnosis_hash': 'bad'}, {'remediation': 'arbitrary'}):
        assert mcs_requests.validate({**req, **changes}) is not None


def test_cli_unconfirmed_retry_never_opens_reader(monkeypatch, capsys):
    monkeypatch.setattr(mcs_util, 'load_config', lambda: {})
    monkeypatch.setattr(cloud_cli, '_reader', lambda: pytest.fail('unconfirmed read'))
    assert job_cli.main(['retry', '--job-id', '1', '--diagnosis-hash', '0'*64,
                         '--expected-payload-hash', '0'*64, '--remediation', 'investigate']) == 1
    assert '--confirm-human' in capsys.readouterr().out


def test_cli_failed_list_is_content_free_and_public_route_works(world, monkeypatch, capsys):
    monkeypatch.setenv('MCS_LIFECYCLE_PINNED', '1')
    assert mcs_cli.main(['jobs', 'failed']) == 0
    text = capsys.readouterr().out
    assert 'synthetic-private' not in text and 'project_id' not in text
    report = json.loads(text)
    assert report['jobs'][0]['reason_code'] == 'unknown'


def _retry_args(req):
    return ['retry', '--job-id', str(req['job_id']), '--diagnosis-hash', req['diagnosis_hash'],
            '--expected-payload-hash', req['expected_payload_hash'], '--remediation', req['remediation'],
            '--additional-attempts', '1', '--confirm-human', '--reason', req['reason']]


@pytest.mark.parametrize("manual_limit, expected", [(None, "上限に達しています"), (7, "を省いてください")])
def test_failed_job_hints_respect_the_stored_limit_without_changing_json(world, monkeypatch, capsys,
                                                                        manual_limit, expected):
    ledger, job, payload, cfg = world
    if manual_limit:
        ledger.db.execute("UPDATE fetch_jobs SET payload=? WHERE job_id=?",
                          (json.dumps({**payload, 'manual_attempt_limit': manual_limit}), job))
        ledger.db.commit()
    args = ['failed', '--job-id', str(job)]
    req = request(world)
    assert job_cli.main(args) == 0
    pipe = capsys.readouterr()
    assert not pipe.err
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stderr, 'isatty', lambda: True)
    assert job_cli.main(args) == 0
    terminal = capsys.readouterr()
    assert terminal.out == pipe.out
    assert json.loads(pipe.out)['jobs'][0]['diagnosis_hash'] == req['diagnosis_hash']
    assert expected in terminal.err.replace('\n', '') and '--additional-attempts' in terminal.err
    assert 'synthetic-private' not in terminal.err
    ledger.db.execute("UPDATE fetch_jobs SET state='pending' WHERE job_id=?", (job,))
    ledger.db.commit()
    assert job_cli.main(args) == 0
    blocked = capsys.readouterr()
    assert 'blockers' in blocked.err and '--additional-attempts' not in blocked.err


@pytest.mark.parametrize("key, value", [("--diagnosis-hash", "synthetic-private"),
                                        ("--expected-payload-hash", "synthetic-private"),
                                        ("--command-id", ""), ("--job-id", "0")])
def test_bad_fields_identify_the_option_before_reading(world, monkeypatch, capsys, key, value):
    monkeypatch.setattr(cloud_cli, '_reader', lambda: pytest.fail('unexpected read'))
    args = _retry_args(request(world)) + ['--command-id', str(uuid.uuid4())]
    args[args.index(key) + 1] = value
    assert job_cli.main(args) == 1
    out = capsys.readouterr().out
    assert key in out and 'synthetic' not in out and '--confirm-human' not in out


def test_job_lost_reply_retains_id_and_replays_once(world, monkeypatch, capsys):
    ledger, job, payload, cfg = world
    args = _retry_args(request(world))
    save = job_cli.locked_command.apply_locked
    before_save = []

    def interrupted(req, **kwargs):
        before_save.append(capsys.readouterr().err)
        assert save(req, **kwargs)['outcome'] == 'applied'
        raise sqlite3.OperationalError('synthetic-private')

    with monkeypatch.context() as patch:
        patch.setattr(sys.stdout, 'isatty', lambda: True)
        patch.setattr(sys.stderr, 'isatty', lambda: True)
        patch.setattr(job_cli.locked_command, 'apply_locked', interrupted)
        assert job_cli.main(args) == 1
    output = capsys.readouterr()
    command_id = ledger.db.execute("SELECT command_id FROM command_receipts").fetchone()[0]
    assert len(before_save) == 1 and command_id in before_save[0]
    assert command_id in output.out and '--command-id' in output.out
    assert '新しいID' in output.out and '記録がない場合' in output.out.replace('\n', '')
    assert 'synthetic' not in output.out + output.err
    assert job_cli.main(args + ['--command-id', command_id]) == 0
    assert json.loads(capsys.readouterr().out)['outcome'] == 'applied'
    assert ledger.db.execute("SELECT count(*) FROM command_receipts").fetchone()[0] == 1
    assert ledger.db.execute("SELECT state FROM fetch_jobs WHERE job_id=?", (job,)).fetchone()[0] == 'pending'


def test_cli_retry_uses_writer_lock_and_identical_command_is_replayable(world, monkeypatch, capsys):
    import writer_lock
    ledger, job, payload, cfg = world
    req = request(world)
    calls = []
    real = writer_lock.acquire_run_lock
    monkeypatch.setattr(writer_lock, 'acquire_run_lock', lambda path: calls.append(path) or real(path))
    args = _retry_args(req) + ['--command-id', req['command_id']]
    assert job_cli.main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert job_cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert len(calls) == 2


@pytest.mark.parametrize('block', ['off', 'legacy'])
def test_matching_diagnosis_cannot_override_blockers(world, block):
    ledger, job, payload, cfg = world
    if block == 'off':
        cfg['semantic']['mode'] = 'off'
    else:
        from inference_version import LEGACY_VERSION
        payload[VERSION_KEY] = LEGACY_VERSION
        ledger.db.execute('UPDATE fetch_jobs SET payload=? WHERE job_id=?', (json.dumps(payload), job))
        ledger.db.commit()
    req = request(world)
    receipt = mcs_requests.apply_command(ledger, req, cfg=cfg)
    assert receipt['error'] == 'retry_blocked'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'failed'


def test_retry_clears_only_the_old_hold_count_and_keeps_attempts(world):
    import semantic_unsent_defers
    ledger, job, payload, cfg = world
    updated, count = semantic_unsent_defers.next_payload(json.dumps(payload), True)
    assert count == 1
    with ledger.db:
        ledger.db.execute("UPDATE fetch_jobs SET payload=? WHERE job_id=?", (updated, job))
    req = request((ledger, job, json.loads(updated), cfg))
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['outcome'] == 'applied'
    row = ledger.db.execute("SELECT attempts,payload FROM fetch_jobs WHERE job_id=?", (job,)).fetchone()
    saved = json.loads(row['payload'])
    assert semantic_unsent_defers.PAYLOAD_KEY not in saved
    assert saved['generation'] == payload['generation'] and row['attempts'] == 6
    assert saved['retry_command_id'] == req['command_id']


def test_retry_below_limit_does_not_extend_attempts(world):
    ledger, job, payload, cfg = world
    ledger.db.execute('UPDATE fetch_jobs SET attempts=2 WHERE job_id=?', (job,))
    ledger.db.commit()
    req = request(world)
    req.pop('additional_attempts')
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['outcome'] == 'applied'
    row = ledger.db.execute('SELECT attempts,payload FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert row[0] == 2 and 'manual_attempt_limit' not in json.loads(row[1])


@pytest.mark.parametrize('invalid', [None, {}, {'mcs_login_id': 123}])
def test_cli_invalid_config_never_opens_reader(tmp_path, monkeypatch, capsys, invalid):
    from contextlib import closing

    # Exercise readers gated on a SQLite header without running ledger migrations.
    (tmp_path / 'data').mkdir()
    with closing(sqlite3.connect(tmp_path / 'data/ledger.db')) as db, db:
        db.execute('CREATE TABLE synthetic (id INTEGER)')
    monkeypatch.setattr(mcs_util, 'HOME', str(tmp_path))
    monkeypatch.setattr(mcs_util, 'load_config_checked', lambda: invalid)
    monkeypatch.setattr(cloud_cli, '_reader', lambda: pytest.fail('invalid config read'))
    assert job_cli.main(['failed']) == 1
    assert 'mcs setup check' in capsys.readouterr().out


def test_config_becomes_unreadable_under_writer_lock_changes_nothing(world, monkeypatch):
    ledger, job, payload, cfg = world
    req = request(world)
    configs = iter([cfg, None])
    monkeypatch.setattr(mcs_util, 'load_config_checked', lambda: next(configs))
    before = ledger.db.total_changes
    args = _retry_args(req) + ['--command-id', req['command_id']]
    assert job_cli.main(args) == 1
    assert ledger.db.total_changes == before
    assert ledger.db.execute('SELECT count(*) FROM command_receipts').fetchone()[0] == 0
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'failed'


@pytest.mark.parametrize('cfg', [None, {}])
def test_direct_diagnosed_retry_requires_valid_config(world, cfg):
    ledger, job, payload, _ = world
    req = request(world)
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == 'config_invalid'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'failed'


def retire_request(world, **extra):
    ledger, job, payload, cfg = world
    req = {'version': 1, 'cmd': 'ops.semantic_retire', 'command_id': str(uuid.uuid4()),
           'actor': 'synthetic-operator', 'human_confirmed': True, 'project_id': 1,
           'job_id': job, 'expected_payload_hash': payload_hash(payload),
           'min_age_days': 30, 'reason': 'synthetic stale unverified job retirement'}
    req.update(extra)
    return req


def prepare_retirable(world):
    ledger, job, payload, cfg = world
    ledger.db.execute("UPDATE fetch_jobs SET state='pending',attempts=0,created_at=1,updated_at=1 WHERE job_id=?", (job,))
    ledger.db.execute("UPDATE messages SET first_seen=1 WHERE message_id=42")
    ledger.db.commit()
    return ledger, job, payload, cfg


def test_semantic_retire_marks_old_unstarted_job_failed_replayably(world):
    ledger, job, payload, cfg = prepare_retirable(world)
    req = retire_request(world)
    first = mcs_requests.apply_command(ledger, req, cfg=cfg)
    assert first['outcome'] == 'applied'
    assert mcs_requests.apply_command(ledger, req, cfg=cfg) == first
    row = ledger.db.execute('SELECT state,attempts,reason_code,next_try,payload FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert row['state'] == 'failed' and row['attempts'] == 0
    assert row['reason_code'] == 'semantic_retired' and row['next_try'] == 0
    assert json.loads(row['payload']) == payload


@pytest.mark.parametrize('change,error', [
    ('young', 'retire_age_unverified'), ('attempted', 'retire_attempted'),
    ('failed', 'retire_not_pending'), ('payload', 'payload_changed')])
def test_semantic_retire_refuses_unproven_or_changed_job(world, change, error):
    ledger, job, payload, cfg = prepare_retirable(world)
    if change == 'young':
        ledger.db.execute('UPDATE fetch_jobs SET created_at=? WHERE job_id=?', (time.time(), job))
    elif change == 'attempted':
        ledger.db.execute('UPDATE fetch_jobs SET attempts=1 WHERE job_id=?', (job,))
    elif change == 'failed':
        ledger.db.execute("UPDATE fetch_jobs SET state='failed' WHERE job_id=?", (job,))
    ledger.db.commit()
    req = retire_request(world)
    if change == 'payload':
        req['expected_payload_hash'] = '0' * 64
    receipt = mcs_requests.apply_command(ledger, req, cfg=cfg)
    assert receipt['error'] == error
    if change != 'failed':
        assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_semantic_retire_validation_requires_human_reason_age_and_hash(world):
    req = retire_request(world)
    for changes in ({'human_confirmed': False}, {'reason': ''}, {'min_age_days': 0}, {'expected_payload_hash': 'bad'}):
        assert mcs_requests.validate({**req, **changes}) is not None


def test_cli_unconfirmed_retire_never_opens_reader(monkeypatch, capsys):
    monkeypatch.setattr(mcs_util, 'load_config', lambda: {})
    monkeypatch.setattr(cloud_cli, '_reader', lambda: pytest.fail('unconfirmed read'))
    assert job_cli.main(['retire', '--job-id', '1', '--expected-payload-hash', '0'*64]) == 1
    assert '--confirm-human' in capsys.readouterr().out


@pytest.mark.parametrize("option, value, bounds", [
    ("--min-age-days", "0", "1〜3650"),
    ("--min-age-days", "3651", "1〜3650"),
    ("--limit", "0", "1〜200"),
    ("--limit", "201", "1〜200"),
])
def test_retirable_rejects_out_of_range_input_before_reading(monkeypatch, capsys, option, value, bounds):
    monkeypatch.setattr(job_cli, "_config", lambda: pytest.fail("unexpected config read"))
    monkeypatch.setattr(cloud_cli, "_reader", lambda: pytest.fail("unexpected ledger read"))
    assert job_cli.main(["retirable", option, value]) == 1
    message = capsys.readouterr().out
    assert option in message and bounds in message


def test_cli_retirable_lists_content_free_hash_for_old_unstarted_jobs(world, capsys):
    ledger, job, payload, cfg = prepare_retirable(world)
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    text = capsys.readouterr().out
    assert 'synthetic-private' not in text and 'project_id' not in text and 'targets' not in text
    report = json.loads(text)
    assert report['jobs'] == [{'job_id': job, 'expected_payload_hash': payload_hash(payload), 'age_days': report['jobs'][0]['age_days']}]
    assert report['jobs'][0]['age_days'] > 30


def test_semantic_retire_rejects_reseeded_or_partially_started_job(world, capsys):
    ledger, job, payload, cfg = prepare_retirable(world)
    # A revival resets attempts and bumps updated_at; the earlier run's
    # output for the target is what proves the job already started.
    ledger.db.execute('UPDATE fetch_jobs SET updated_at=? WHERE job_id=?', (time.time(), job))
    ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES('semantic_summary',1,42,'{}','{}',1)")
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    req = retire_request(world)
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == 'retire_progress_unverified'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_deferred_unrun_job_is_listed_and_retired(world, capsys):
    ledger, job, payload, cfg = prepare_retirable(world)
    # Defers and replay adoption touch updated_at without running the job.
    ledger.db.execute('UPDATE fetch_jobs SET updated_at=?,next_try=? WHERE job_id=?',
                      (time.time(), time.time() + 300, job))
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    report = json.loads(capsys.readouterr().out)
    assert [item['job_id'] for item in report['jobs']] == [job]
    assert report['jobs'][0]['age_days'] > 30
    receipt = mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)
    assert receipt['outcome'] == 'applied'
    row = ledger.db.execute('SELECT state,attempts,reason_code FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert (row['state'], row['attempts'], row['reason_code']) == ('failed', 0, 'semantic_retired')


@pytest.mark.parametrize('first_seen', ['new', None])
def test_old_job_with_a_newly_merged_post_is_neither_listed_nor_retired(world, capsys, first_seen):
    ledger, job, payload, cfg = prepare_retirable(world)
    # A new arrival reseeds the old row: created_at stays, targets grow.
    stamp = time.time() if first_seen == 'new' else None
    ledger.db.execute("INSERT INTO messages(message_id,project_id,parent_id,body_text,body_state,first_seen) "
                      "VALUES(43,1,42,'synthetic-private','full',?)", (stamp,))
    ledger.db.commit()
    ledger.semantic_seed(1, [43], {'source': 'history_import'})
    row = ledger.db.execute('SELECT state,attempts,created_at,payload FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert (row['state'], row['attempts'], row['created_at']) == ('pending', 0, 1)
    merged = json.loads(row['payload'])
    assert merged['targets'] == [42, 43]
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    req = retire_request(world, expected_payload_hash=payload_hash(merged))
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == 'retire_age_unverified'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_refetched_body_of_an_old_post_is_neither_listed_nor_retired(world, capsys):
    import mcs_contract
    ledger, job, payload, cfg = prepare_retirable(world)
    # Capture adopts a new body for the old post: first_seen stays, the
    # capture path records the revision and reseeds the same job.
    ledger.save_messages([mcs_contract.Message(
        message_id=42, project_id=1, parent_id=None, sender_id=7, sender_name='synthetic', sender_type='user',
        profession='', organization='', posted_at='2026-01-01T00:00:00+09:00',
        body_html='<p>synthetic refetched body</p>', body_state='full', is_unread=False, reply_count=0)],
        project_id=1, semantic=True)
    assert ledger.db.execute('SELECT first_seen FROM messages WHERE message_id=42').fetchone()[0] == 1
    assert ledger.db.execute('SELECT count(*) FROM message_revisions WHERE message_id=42').fetchone()[0] > 0
    row = ledger.db.execute('SELECT state,attempts,created_at,payload FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert (row['state'], row['attempts'], row['created_at']) == ('pending', 0, 1)
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    req = retire_request(world, expected_payload_hash=payload_hash(json.loads(row['payload'])))
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == 'retire_age_unverified'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


@pytest.mark.parametrize('state,created,downloaded,eligible', [
    ('pending', 1, None, True), ('pending', None, None, False),
    ('downloaded', 1, 2, True), ('downloaded', 1, None, False),
    ('downloaded', 1, float('-inf'), False), ('downloaded', 1, 'new', False),
])
def test_retirement_requires_known_attachment_times(world, state, created, downloaded, eligible):
    ledger, job, _, cfg = prepare_retirable(world)
    with ledger.db:
        ledger.db.execute("INSERT INTO attachments(message_id,file_id,state,created_at,downloaded_at) "
                          "VALUES(42,'synthetic',?,?,?)", (state, created, downloaded))
    jobs, _ = job_cli._retirable_jobs(ledger.db, 30, 1)
    assert [item['job_id'] for item in jobs] == ([job] if eligible else [])
    receipt = mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)
    if eligible:
        assert receipt['outcome'] == 'applied'
    else:
        assert receipt['error'] == 'retire_age_unverified'
        assert ledger.db.execute("SELECT state FROM fetch_jobs WHERE job_id=?", (job,)).fetchone()[0] == 'pending'


def test_withdrawn_attachment_restamps_input_and_blocks_retirement(world, capsys):
    import mcs_contract
    ledger, job, payload, cfg = prepare_retirable(world)

    def capture(files):
        ledger.save_messages([mcs_contract.Message(
            message_id=42, project_id=1, parent_id=None, sender_id=7, sender_name='synthetic', sender_type='user',
            profession='', organization='', posted_at='2026-01-01T00:00:00+09:00',
            body_html='<p>synthetic body</p>', body_state='full', is_unread=False, reply_count=0,
            attachments=[mcs_contract.Attachment('f1', 'synthetic.pdf', 'https://example.invalid/f1')] if files else [],
            files_present=True)], project_id=1, semantic=True)

    capture(True)
    # Make every stored time old, so only the recorded input change can tell.
    with ledger.db:
        ledger.db.execute("UPDATE fetch_jobs SET created_at=1,updated_at=1,"
                          "payload=json_set(payload,'$.input_changed_at',1) WHERE job_id=?", (job,))
        ledger.db.execute('UPDATE messages SET first_seen=1 WHERE message_id=42')
        ledger.db.execute('UPDATE message_revisions SET observed_at=1 WHERE message_id=42')
        ledger.db.execute('UPDATE attachments SET created_at=1,downloaded_at=1 WHERE message_id=42')
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert [item['job_id'] for item in json.loads(capsys.readouterr().out)['jobs']] == [job]
    capture(False)  # the file is withdrawn; its stored times do not change
    assert tuple(ledger.db.execute("SELECT state,created_at FROM attachments WHERE message_id=42").fetchone()) == ("withdrawn", 1)
    row = ledger.db.execute('SELECT state,attempts,payload FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    stored = json.loads(row['payload'])
    assert (row['state'], row['attempts']) == ('pending', 0) and stored['input_changed_at'] > 1
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    req = retire_request(world, expected_payload_hash=payload_hash(stored))
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == 'retire_age_unverified'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_reply_only_job_with_root_bundle_is_neither_listed_nor_retired(world, capsys):
    from semantic_policy import KIND_BUNDLE
    ledger, job, payload, cfg = prepare_retirable(world)
    # The worker records the thread bundle on the root before assessing a reply.
    reply_payload = {**payload, 'targets': [43]}
    ledger.db.execute("INSERT INTO messages(message_id,project_id,parent_id,body_text,body_state,first_seen) "
                      "VALUES(43,1,42,'synthetic-private','full',1)")
    ledger.db.execute('UPDATE fetch_jobs SET payload=? WHERE job_id=?', (json.dumps(reply_payload), job))
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert [item['job_id'] for item in json.loads(capsys.readouterr().out)['jobs']] == [job]
    ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES(?,1,42,'{}','{}',1)",
                      (KIND_BUNDLE,))
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    req = retire_request(world, expected_payload_hash=payload_hash(reply_payload))
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['error'] == 'retire_progress_unverified'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_touched_job_with_attempts_is_neither_listed_nor_retired(world, capsys):
    ledger, job, payload, cfg = prepare_retirable(world)
    ledger.db.execute('UPDATE fetch_jobs SET attempts=1,updated_at=? WHERE job_id=?', (time.time(), job))
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    assert mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)['error'] == 'retire_attempted'
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_semantic_retired_job_is_not_automatically_revived(world):
    ledger, job, payload, cfg = prepare_retirable(world)
    req = retire_request(world)
    assert mcs_requests.apply_command(ledger, req, cfg=cfg)['outcome'] == 'applied'
    ledger.db.execute('UPDATE fetch_jobs SET updated_at=1 WHERE job_id=?', (job,))
    ledger.db.commit()
    import semantic_drain
    assert semantic_drain.revive_failed(ledger, now=time.time(), cfg=cfg)['revived'] == 0
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'failed'


def test_cli_retirable_skips_rows_with_progress_before_the_display_limit(world, capsys):
    ledger, job, payload, cfg = prepare_retirable(world)
    # Fill the first page with rows that already have semantic output; the one
    # untouched job after them must still be shown.
    for n in range(3):
        mid = 100 + n
        ledger.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,next_try,created_at,updated_at) "
                          "VALUES('semantic',1,?,?,'pending',0,1,1)",
                          (mid, json.dumps({**payload, 'targets': [mid]}, sort_keys=True)))
        ledger.db.execute("INSERT INTO messages(message_id,project_id,body_text,body_state) VALUES(?,1,'synthetic-private','full')", (mid,))
        ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                          "VALUES('semantic_summary',1,?,'{}','{}',1)", (mid,))
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30', '--limit', '1']) == 0
    out = json.loads(capsys.readouterr().out)
    assert [item['job_id'] for item in out['jobs']] == [job]
    assert out['truncated'] is False


def test_cli_retirable_skips_malformed_payload_json(world, capsys):
    ledger, job, payload, cfg = prepare_retirable(world)
    ledger.db.execute("INSERT INTO messages(message_id,project_id,body_text,body_state) VALUES(43,1,'synthetic-private','full')")
    ledger.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,next_try,created_at,updated_at) "
                      "VALUES('semantic',1,43,'{invalid','pending',0,0,0)")
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    out = json.loads(capsys.readouterr().out)
    assert [item['job_id'] for item in out['jobs']] == [job]


@pytest.mark.parametrize('problem', ['target_range', 'root_range', 'blob', 'too_large', 'infinite_time',
                                     'negative_time', 'unknown_seen', 'negative_change'])
def test_unverifiable_job_is_neither_listed_nor_retired(world, capsys, problem):
    from operation_contract import RETRY_PAYLOAD_MAX_BYTES
    ledger, job, payload, cfg = prepare_retirable(world)
    if problem == 'target_range':
        payload['targets'] = [42, 2**63]
    if problem == 'too_large':
        payload['padding'] = 'x' * RETRY_PAYLOAD_MAX_BYTES
    if problem == 'negative_change':
        payload['input_changed_at'] = -1
    raw = json.dumps(payload)
    stamp = {'infinite_time': float('-inf'), 'negative_time': -1}.get(problem, 1)
    with ledger.db:
        if problem == 'root_range':
            ledger.db.execute("UPDATE fetch_jobs SET message_id=0 WHERE job_id=?", (job,))
        if problem == 'unknown_seen':
            ledger.db.execute("UPDATE messages SET first_seen=? WHERE message_id=42", (float('-inf'),))
        ledger.db.execute("UPDATE fetch_jobs SET payload=?,created_at=?,updated_at=? WHERE job_id=?",
                          (raw.encode() if problem == 'blob' else raw, stamp, stamp, job))
    assert job_cli.main(['retirable']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    request = retire_request(world)
    receipt = mcs_requests.apply_command(ledger, request, cfg=cfg)
    age_problem = problem in ('infinite_time', 'negative_time', 'unknown_seen', 'negative_change')
    assert receipt['error'] == ('retire_age_unverified' if age_problem else 'invalid_payload')
    assert mcs_requests.apply_command(ledger, request, cfg=cfg) == receipt
    assert ledger.db.execute('SELECT state FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()[0] == 'pending'


def test_retirable_stops_reading_after_proving_truncation(world, capsys, monkeypatch):
    ledger, job, payload, _ = prepare_retirable(world)
    with ledger.db:
        ledger.db.executemany(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,next_try,created_at,updated_at) "
            "VALUES('semantic',1,?,?,'pending',0,1,1)",
            [(mid, json.dumps({**payload, 'targets': [mid]})) for mid in (101, 102, 103)])
    monkeypatch.setattr(cloud_cli, 'READ_ROWS', 2)
    assert job_cli.main(['retirable', '--limit', '1']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['truncated'] is True
    assert [item['job_id'] for item in report['jobs']] == [job]


def test_retire_checks_progress_on_the_targets_that_were_confirmed(world):
    ledger, job, payload, cfg = prepare_retirable(world)
    # Older stored JSON permits duplicate non-version keys. Python takes
    # the last targets value, but a SQL path may resolve the first one.
    raw = '{"targets":[43],' + json.dumps(payload)[1:]
    with ledger.db:
        ledger.db.execute("UPDATE fetch_jobs SET payload=? WHERE job_id=?", (raw, job))
        ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,created_at) "
                          "VALUES('semantic_summary',1,42,1)")
    receipt = mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)
    assert receipt['error'] == 'retire_progress_unverified'


def test_retired_job_is_diagnosed_as_retired_not_as_an_unknown_failure(world):
    ledger, job, payload, cfg = prepare_retirable(world)
    assert mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)['outcome'] == 'applied'
    ledger.db.execute('BEGIN')
    report = job_diagnostics.diagnose_job(ledger.db, cfg, job)
    ledger.db.rollback()
    assert report['reason_code'] == 'semantic_retired'
    assert report['remediation_code'] == 'retired' and 'retired' in report['blockers']
    assert 'reason_unverified' not in report['warnings']


def test_retired_job_is_refused_by_retry_routes_without_a_diagnosis(world):
    """The control route (Hermes /mcs, mcs_view) sends ops.retry without a
    diagnosis; its preview and its writer refuse a retired job like jobs retry."""
    from types import SimpleNamespace
    from adapters.common.human_commands import _semantic_job
    ledger, job, payload, cfg = prepare_retirable(world)
    assert mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)['outcome'] == 'applied'
    ledger.db.execute('BEGIN')
    try:
        assert _semantic_job(SimpleNamespace(db=ledger.db), 1, job) == (None, 'retry_blocked', None)
    finally:
        ledger.db.rollback()
    req = {'version': 1, 'cmd': 'ops.retry', 'command_id': str(uuid.uuid4()),
           'actor': 'synthetic-operator', 'human_confirmed': True, 'project_id': 1,
           'job_id': job, 'expected_payload_hash': payload_hash(payload)}
    receipt = mcs_requests.apply_command(ledger, req, cfg=cfg)
    assert (receipt['outcome'], receipt['error']) == ('rejected', 'retry_blocked')
    row = ledger.db.execute('SELECT state,reason_code FROM fetch_jobs WHERE job_id=?', (job,)).fetchone()
    assert (row['state'], row['reason_code']) == ('failed', 'semantic_retired')
    # The diagnosis keeps reporting the retirement as its own blocker only.
    ledger.db.execute('BEGIN')
    report = job_diagnostics.diagnose_job(ledger.db, cfg, job)
    ledger.db.rollback()
    assert 'retired' in report['blockers'] and 'retry_blocked' not in report['blockers']


@pytest.mark.parametrize('kind', ['semantic_facts_v4', 'semantic_extraction_chunk_v2', 'semantic_coverage'])
def test_current_semantic_outputs_prove_progress_for_retire_and_retirable(world, capsys, kind):
    ledger, job, payload, cfg = prepare_retirable(world)
    ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES(?,1,42,'{}','{}',1)",
                      (kind,))
    ledger.db.commit()
    assert job_cli.main(['retirable', '--min-age-days', '30']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'] == []
    assert mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)['error'] == 'retire_progress_unverified'


def test_usage_reserved_by_a_failed_attempt_does_not_block_retire(world):
    ledger, job, payload, cfg = prepare_retirable(world)
    ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                      "VALUES('semantic_usage',1,42,'{}','{}',1)")
    ledger.db.commit()
    assert mcs_requests.apply_command(ledger, retire_request(world), cfg=cfg)['outcome'] == 'applied'


def test_a_job_stopped_by_the_unsent_defer_limit_names_that_reason(world):
    ledger, job, _, cfg = world
    with ledger.db:
        ledger.db.execute("UPDATE fetch_jobs SET reason_code='semantic_unsent_defer_limit' WHERE job_id=?",
                          (job,))
    ledger.db.execute('BEGIN')
    report = job_diagnostics.diagnose_job(ledger.db, cfg, job)
    ledger.db.rollback()
    # the limit consumes no attempt, so no run metric binds it: it was shown as unknown
    assert report['reason_code'] == 'semantic_unsent_defer_limit'
    assert report['reason_basis'] == 'job_reason_code'
    assert report['remediation_code'] == 'investigate'
    assert 'ローカルLLM' in report['remedy']['description']
    assert 'reason_unverified' not in report['warnings']
