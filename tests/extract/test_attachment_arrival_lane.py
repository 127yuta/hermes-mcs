"""New attachments start before the scan of settled ones; fully synthetic rows and stub models."""
from contextlib import nullcontext
import hashlib
import json
import time

import pytest

import attachment_inference as inference
import attachment_ocr as ocr
import extract_llm
import local_llm
import mcs_ocr
from common_testkit import make_ledger
from extract_testkit import _message

BLOB = b'\x89PNG\r\n\x1a\nsynthetic image bytes'
SHA = hashlib.sha256(BLOB).hexdigest()
BASE = 1000.0


def _pages(text='完全合成の資料です。'):
    return [{'page': 1, 'engine': 'yomitoku', 'text': text, 'text_hash': ocr._hash(text)}]


class Case:
    """One temporary ledger with stubbed OCR and local-model calls."""

    def __init__(self, tmp_path, monkeypatch):
        self.ledger = make_ledger(tmp_path, data_dir=True)
        self.db = self.ledger.db
        self.root = tmp_path / 'data'
        (self.root / 'attachments').mkdir()
        self.cfg = {'attachment_ocr': {'enabled': True, 'executable': '/synthetic/venv/bin/yomitoku'},
                    'extract_llm': {}}
        self.ledger.ensure_patient(1)
        self.ledger.save_messages([_message(mid, body=f'完全合成の投稿{mid}') for mid in range(1, 65)])
        self.read, self.asked = [], []        # attachment ids read by OCR, page keys sent to the model
        self.settled, self.paused = set(), set()
        self.no_occurrence = set()
        self.memory = True

        monkeypatch.setattr(ocr.os, 'access', lambda *args: True)
        monkeypatch.setattr(ocr.os.path, 'isfile', lambda path: True)
        monkeypatch.setattr(ocr.writer_lock, 'updater_state', lambda: (False, 1))
        monkeypatch.setattr(ocr, 'load_config', lambda: self.cfg)
        monkeypatch.setattr(ocr, '_runtime', lambda *args: _pages('新しい合成資料です。'))
        occurrence, settle = ocr._source_occurrence, ocr._settle
        monkeypatch.setattr(ocr, '_source_occurrence', lambda db, source: (
            None if source['attachment_id'] in self.no_occurrence else occurrence(db, source)))

        def record_settle(ledger, source, *args, **kwargs):
            self.read.append(source['attachment_id'])
            return settle(ledger, source, *args, **kwargs)

        monkeypatch.setattr(ocr, '_settle', record_settle)
        monkeypatch.setattr(extract_llm, '_context_memory_available', lambda: self.memory)

        checkpoints = inference.attachment_inference_checkpoints
        monkeypatch.setattr(extract_llm, '_writer_current', lambda **kwargs: True)
        monkeypatch.setattr(extract_llm, 'disk_free_mb', lambda db: 10**6)
        monkeypatch.setattr(extract_llm, 'pin_target', lambda target: nullcontext())
        monkeypatch.setattr(local_llm, 'background_scope', lambda root: nullcontext())
        monkeypatch.setattr(local_llm, 'resolve', lambda cfg: None)
        monkeypatch.setattr(local_llm, 'call_route', lambda name: nullcontext())
        monkeypatch.setattr(inference, '_local_checkpoints', lambda *args, **kwargs: {})
        monkeypatch.setattr(checkpoints, 'replayed', lambda meta: False)
        monkeypatch.setattr(checkpoints, 'repair_paused',
                            lambda db, source, cfg, **kwargs: source['source_key'] in self.paused)
        monkeypatch.setattr(extract_llm, 'llm_extract', lambda body, **kwargs: {'symptoms': []})
        monkeypatch.setattr(inference, '_stored', lambda db, pid, key, stage, cfg: (
            {'artifact_id': 1} if (key, stage) in self.settled else None))

        def save(ledger, source, cfg, generation, stage, *args, **kwargs):
            self.asked.append(source['source_key'])
            self.settled.add((source['source_key'], stage))
            return True

        monkeypatch.setattr(inference, '_save', save)

    def attach(self, aid, at, *, done=False):
        """Add one downloaded attachment; ``done`` also stores its OCR text and local result."""
        path = self.root / 'attachments' / str(aid)
        if not done:
            path.write_bytes(BLOB)
        mid = 1 + aid % 64
        self.db.execute("INSERT INTO attachments(attachment_id,message_id,file_id,name,local_path,bytes,sha256,"
                        "state,downloaded_at) VALUES(?,?,?,'合成.png',?,?,?,'downloaded',?)",
                        (aid, mid, f'f{aid}', str(path), len(BLOB), SHA, at))
        if done:
            self.settled.add((self.text(aid), 'local'))
        self.db.commit()

    def text(self, aid):
        """Store OCR text for an attachment without running OCR; return its page key."""
        pages = _pages()
        doc = {'schema': ocr.SCHEMA, 'attachment_id': aid, 'input_sha256': SHA, 'input_bytes': len(BLOB),
               'engine': 'yomitoku', 'engine_version': ocr.ENGINE_VERSION,
               'runtime_contract': ocr.RUNTIME_CONTRACT, 'state': 'complete', 'pages': pages,
               'text_hash': ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True)),
               'attempts': 1, 'next_try': 0, 'reason': ''}
        cursor = self.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
            "VALUES(?,1,?,?,'yomitoku',?,1)",
            (ocr.KIND, 1 + aid % 64, json.dumps(doc), json.dumps({'attachment_id': aid})))
        self.db.commit()
        return f'attachment_ocr:{cursor.lastrowid}:1'

    def ocr(self):
        return ocr.run_pending(self.ledger, self.cfg)

    def infer(self, stage='local'):
        return inference.run_pending(self.ledger, self.cfg, stage=stage, deadline=time.monotonic() + 300)

    def path(self, name):
        return self.root / f'attachment_{name}_cursor.json'

    def cursor(self, name):
        return json.loads(self.path(name).read_text())

    def arrivals(self):
        return [row[0] for row in ocr._lane_rows(self.db, ocr._load_cursor(self.db, self.path('ocr')), 'arrival')]


@pytest.fixture
def case(tmp_path, monkeypatch):
    value = Case(tmp_path, monkeypatch)
    yield value
    value.ledger.close()


def _settled_pile(case, count):
    for aid in range(1, count + 1):
        case.attach(aid, BASE, done=True)


@pytest.mark.parametrize('idle_calls', [2, 3])
def test_new_attachment_behind_600_settled_ones_starts_within_two_calls(case, idle_calls):
    _settled_pile(case, 600)
    for _ in range(idle_calls):
        assert case.ocr()['complete'] == case.infer()['done'] == 0
    case.attach(601, BASE + 1)
    for _ in range(2):
        case.ocr()
    assert case.read == [601]
    for _ in range(2):
        case.infer()
    assert len(case.asked) == 1 and case.asked[0].startswith('attachment_ocr:')


def test_steady_arrivals_do_not_stop_history(case):
    for aid in range(1, 11):              # waiting before the arrival position exists
        case.attach(aid, BASE)
    case.ocr()
    for step in range(8):
        case.attach(100 + step, BASE + 1 + step)
        before = case.cursor('ocr')['after']
        case.ocr()
        if step % 2 == 0:
            assert case.cursor('ocr')['after'] > before
    # Every other call kept working through the old rows, one of the others went to the patient
    # lane, and the new rows went in arrival order.
    assert [aid for aid in case.read[1:] if aid < 100] == [2, 3, 4, 5, 6, 7]
    assert [aid for aid in case.read[1:] if aid >= 100] == [100, 101]


@pytest.mark.parametrize('name,arrival', [('ocr', 'recent_at'), ('inference_local', 'recent')])
@pytest.mark.parametrize('per_call', [1, 3])
def test_steady_arrivals_bound_the_wait_of_every_lane(case, name, arrival, per_call):
    run, started = (case.ocr, case.read) if name == 'ocr' else (case.infer, case.asked)

    def add(aid):
        case.attach(aid, BASE + aid)
        if name != 'ocr':
            case.text(aid)

    for aid in range(1, 11):              # waiting before the arrival position exists
        add(aid)
    run()
    moved = {'offset': [], 'after': [], arrival: []}
    for call in range(1, 17):
        for extra in range(per_call):
            add(100 + call * per_call + extra)
        before = case.cursor(name)
        run()
        for key, calls in moved.items():
            if case.cursor(name)[key] != before[key]:
                calls.append(call)
    assert len(started) == 17             # every call started one row
    # History keeps every other call; recent active patients and new rows wait at most four calls.
    assert moved == {'offset': [2, 6, 10, 14], 'after': [1, 3, 5, 7, 9, 11, 13, 15], arrival: [4, 8, 12, 16]}


def test_worked_arrival_lane_does_not_fall_through_ocr(case):
    case.attach(1, BASE)
    case.path('ocr').write_text(json.dumps(
        {'after': 0, 'offset': 0, 'turn': 0, 'recent_at': BASE, 'recent_id': 1}))
    case.attach(2, BASE + 1)
    assert ocr.run_pending(case.ledger, case.cfg, limit=2)['complete'] == 1
    assert case.read == [2]


def test_steady_new_ocr_results_do_not_stop_inference_history(case):
    for aid in range(1, 11):
        case.attach(aid, BASE)
    old = [case.text(aid) for aid in range(1, 11)]
    case.infer()
    fresh = []
    for step in range(8):
        case.attach(100 + step, BASE + 1 + step)
        fresh.append(case.text(100 + step))
        before = case.cursor('inference_local')['after']
        case.infer()
        if step % 2 == 0:
            assert case.cursor('inference_local')['after'] > before
    assert [key for key in case.asked[1:] if key in old] == old[:4]
    assert [key for key in case.asked[1:] if key in fresh] == [
        fresh[0], fresh[1], fresh[3], fresh[2]]      # the patient lane takes its newest result first


def test_worked_arrival_lane_does_not_fall_through_inference(case):
    case.attach(1, BASE)
    old_key = case.text(1)
    old_artifact = int(old_key.split(':')[1])
    case.path('inference_local').write_text(json.dumps(
        {'after': 0, 'page': 0, 'offset': 0, 'priority_page': 0, 'turn': 0,
         'recent': old_artifact + 1, 'recent_page': 0}))
    case.attach(2, BASE + 1)
    new_key = case.text(2)
    result = inference.run_pending(case.ledger, case.cfg, stage='local',
                                   deadline=time.monotonic() + 300, limit=2)
    assert result['done'] == 1 and case.asked == [new_key]


def test_unbound_arrival_is_counted_once(case):
    _settled_pile(case, 600)
    for _ in range(2):
        case.ocr()
    case.attach(601, BASE + 1)
    case.no_occurrence.add(601)
    # The later calls scan other settled rows; the arrival lane never counts the row again.
    assert [case.ocr()['deferred'] for _ in range(2)] == [1, 0]
    assert case.arrivals() == [] and case.read == []


def test_paused_arrival_is_counted_once(case):
    _settled_pile(case, 200)
    for _ in range(2):
        case.infer()
    case.attach(201, BASE + 1)
    case.paused.add(case.text(201))
    results = [case.infer() for _ in range(3)]
    assert [result['deferred'] for result in results] == [1, 0, 0]
    assert results[0]['defer_reasons'] == {'quality_paused': 1} and case.asked == []


@pytest.mark.parametrize('calls', [1, 2])
def test_row_seen_by_both_lanes_of_one_call_is_counted_once(case, calls):
    case.attach(1, BASE, done=True)
    for _ in range(calls):
        case.ocr()
        case.infer()
    # The priority or history lane wraps to this row in the same call as the arrival lane.
    for name, keys in (('ocr', ('after', 'offset')),
                       ('inference_local', ('after', 'page', 'offset', 'priority_page'))):
        case.path(name).write_text(json.dumps({**case.cursor(name), **dict.fromkeys(keys, 0)}))
    case.attach(2, BASE + 1)
    case.no_occurrence.add(2)
    case.paused.add(case.text(2))
    assert case.infer()['deferred'] == 1
    case.db.execute('DELETE FROM artifacts WHERE artifact_id=(SELECT MAX(artifact_id) FROM artifacts WHERE kind=?)',
                    (ocr.KIND,))
    case.db.commit()
    assert case.ocr()['deferred'] == 1


@pytest.mark.parametrize('lane', ['arrival', 'priority', 'history'])
def test_memory_shortage_moves_no_position(case, lane):
    if lane != 'arrival':
        case.attach(1, BASE)
        case.path('ocr').write_text(json.dumps({'after': 0, 'offset': 0, 'turn': int(lane == 'history')}))
    else:
        case.attach(1, BASE, done=True)
        for _ in range(2):
            case.ocr()
        case.attach(2, BASE + 1)
    case.infer()
    before = ocr._load_cursor(case.db, case.path('ocr'))
    inference_before = case.path('inference_local').read_bytes()
    case.memory = False
    result = case.ocr()
    assert result['reason'] == 'memory_deferred' and result['deferred'] == 1 and case.read == []
    assert case.cursor('ocr') == {**before, 'turn': before['turn'] + 1}
    assert case.infer()['deferred'] == 1
    assert case.path('inference_local').read_bytes() == inference_before
    case.memory = True
    for _ in range(2):
        case.ocr()
    assert case.read == [2 if lane == 'arrival' else 1]


OLD_OCR = {'after': 1, 'offset': 1, 'turn': 6}
OLD_INFERENCE = {'after': 1, 'page': 0, 'offset': 1, 'priority_page': 0, 'turn': 6}


@pytest.mark.parametrize('saved', [
    OLD_OCR, None, 'not json', [1], {**OLD_OCR, 'after': -1}, {**OLD_OCR, 'recent_at': 0},
    {**OLD_OCR, 'recent_id': 0}, {**OLD_OCR, 'recent_at': 'x', 'recent_id': 0},
    {**OLD_OCR, 'recent_at': -1, 'recent_id': 0}, {**OLD_OCR, 'recent_at': 0, 'recent_id': True},
    {**OLD_OCR, 'recent_at': 0, 'recent_id': 10**30}])
def test_unusable_ocr_position_never_reaches_back(case, saved):
    for aid in range(1, 6):
        case.attach(aid, BASE + aid)
    if saved is not None:
        case.path('ocr').write_text(saved if isinstance(saved, str) else json.dumps(saved))
    assert case.arrivals() == []
    case.ocr()
    cursor = case.cursor('ocr')
    assert (cursor['recent_at'], cursor['recent_id']) == (BASE + 5, 5)
    # Usable old positions are kept even when only the new keys are unusable.
    kept = isinstance(saved, dict) and saved['after'] == 1
    assert case.read == [2 if kept else 1] and cursor['turn'] == (7 if kept else 1)


@pytest.mark.parametrize('saved', [
    OLD_INFERENCE, None, 'not json', [1], {**OLD_INFERENCE, 'after': -1}, {**OLD_INFERENCE, 'recent': 0},
    {**OLD_INFERENCE, 'recent': 'x', 'recent_page': 0}, {**OLD_INFERENCE, 'recent': 0, 'recent_page': -1},
    {**OLD_INFERENCE, 'recent': 10**30, 'recent_page': 0}])
def test_unusable_inference_position_never_reaches_back(case, saved):
    keys = []
    for aid in range(1, 6):
        case.attach(aid, BASE + aid)
        keys.append(case.text(aid))
    if saved is not None:
        case.path('inference_local').write_text(saved if isinstance(saved, str) else json.dumps(saved))
    case.infer()
    cursor = case.cursor('inference_local')
    newest = int(keys[-1].split(':')[1])
    assert (cursor['recent'], cursor['recent_page']) == (newest + 1, 0) and len(case.asked) == 1
    kept = isinstance(saved, dict) and saved['after'] == 1
    assert cursor['offset'] == (2 if kept else 1) and cursor['turn'] == (7 if kept else 1)


@pytest.mark.parametrize('name,arrival', [
    ('ocr', {'recent_at': BASE + 0.5, 'recent_id': 4}),
    ('inference_local', {'recent': 5, 'recent_page': 2}),
    ('inference_cloud', {}),
])
def test_old_cursor_bounds_are_independent_of_arrivals(case, name, arrival):
    old = OLD_OCR if name == 'ocr' else {**OLD_INFERENCE, 'page': 2, 'priority_page': 3}
    path = case.path(name)

    def load(positions):
        path.write_text(json.dumps({**positions, **arrival}))
        if name == 'ocr':
            return ocr._load_cursor(case.db, path)
        return inference._load_cursor(case.db, path, arrivals=name == 'inference_local')

    reset = {**dict.fromkeys(old, 0), **arrival}
    for key in old:
        for value in (0, 2**63 - 1):
            saved = {**old, key: value}
            assert load(saved) == {**saved, **arrival}
        for invalid in (-1, True, 1.0, 2**63):
            assert load({**old, key: invalid}) == reset, (key, invalid)


@pytest.mark.parametrize('key,turn', [('after', 1), ('offset', 0)])
def test_rescan_skips_settled_attachments_and_pages(case, key, turn):
    case.attach(1, BASE, done=True)
    case.attach(2, BASE + 1)
    broken = {key: 2**63, 'turn': turn}
    case.path('ocr').write_text(json.dumps({**OLD_OCR, **broken}))
    case.path('inference_local').write_text(json.dumps({**OLD_INFERENCE, **broken}))

    assert case.ocr()['complete'] == case.infer()['done'] == 1
    assert case.ocr()['complete'] == case.infer()['done'] == 0
    current = ocr.current(case.db, 2)
    assert case.read == [2] and case.asked == [f"attachment_ocr:{current['artifact_id']}:1"]


def test_cloud_rescan_waits_for_paid_recovery_and_skips_recovered_page(case, monkeypatch):
    import attachment_paid_results as journal

    case.attach(1, BASE)
    key = case.text(1)
    case.settled.add((key, 'local'))
    broken = {**OLD_INFERENCE, 'offset': 2**63}
    case.path('inference_cloud').write_text(json.dumps(broken))

    def unreadable_journal(root):
        raise OSError('synthetic journal unavailable')

    with monkeypatch.context() as blocked:
        blocked.setattr(journal, 'pending', unreadable_journal)
        assert case.infer('cloud') == {'done': 0, 'deferred': 1}
        assert case.cursor('inference_cloud') == broken

    case.settled.add((key, 'cloud'))
    monkeypatch.setattr(inference.attachment_extraction, 'owned_cloud_unit',
                        lambda *args: pytest.fail('recovered page reached cloud dispatch checks'))
    assert case.infer('cloud') == {'done': 0, 'deferred': 0}
    assert case.cursor('inference_cloud') == {**OLD_INFERENCE, 'after': 0, 'turn': 1}


def test_arrivals_follow_download_time_not_attachment_id(case):
    case.attach(10, BASE, done=True)
    case.attach(20, BASE, done=True)
    case.ocr()
    assert (case.cursor('ocr')['recent_at'], case.cursor('ocr')['recent_id']) == (BASE, 20)
    case.attach(15, BASE)                  # same time, lower id: already behind the position
    case.attach(25, BASE)                  # same time, higher id
    case.attach(30, BASE + 1)
    case.attach(5, BASE + 1)               # downloaded later although its id is the lowest
    case.attach(40, None)                  # no download time: only the other lanes can reach it
    assert case.arrivals() == [25, 5, 30]
    for _ in range(12):
        case.ocr()
    assert sorted(case.read) == [5, 15, 25, 30, 40]
    assert (case.cursor('ocr')['recent_at'], case.cursor('ocr')['recent_id']) == (BASE + 1, 30)


def test_cloud_stage_keeps_its_two_lanes_and_cursor(case):
    keys = []
    for aid in range(1, 71):
        case.attach(aid, BASE)
        keys.append(int(case.text(aid).split(':')[1]))
    seen = []
    for _ in range(5):
        assert case.infer('cloud') == {'done': 0, 'deferred': 0}
        seen.append(case.cursor('inference_cloud'))
    row = {'after': 0, 'page': 0, 'offset': 64, 'priority_page': 0, 'turn': 1}
    history = {**row, 'after': keys[63] + 1, 'turn': 2}
    assert seen == [row, history, {**history, 'offset': 70, 'turn': 3},
                    {**history, 'after': keys[69] + 1, 'offset': 70, 'turn': 4},
                    {**history, 'after': keys[69] + 1, 'offset': 0, 'turn': 5}]


@pytest.mark.parametrize('held', [1, 256])
def test_ocr_drain_holds_each_unencodable_attachment_once_across_lanes(case, monkeypatch, held):
    with case.db:
        case.db.execute('UPDATE messages SET body_text=? WHERE message_id=1', (b'synthetic',))
        case.db.executemany("INSERT INTO attachments(attachment_id,message_id,file_id,state,sha256,bytes,downloaded_at) "
                            "VALUES(?,1,?,'downloaded',?,?,?)",
                            [(aid, f'held-{aid}', SHA, len(BLOB), BASE) for aid in range(1, held + 1)])
    for aid in (held + 1, held + 2):
        case.attach(aid, BASE)
    monkeypatch.setattr(mcs_ocr, 'DATA', str(case.root))
    monkeypatch.setattr(mcs_ocr.writer_lock, 'restart_intent_active', lambda *args, **kwargs: False)
    monkeypatch.setattr(mcs_ocr, '_reconcile_terminal_cloud_loss', lambda *args: None)
    monkeypatch.setattr(inference, 'run_pending', lambda *a, **kw: {'done': 0, 'deferred': 0})
    result = mcs_ocr._drain_stages(case.ledger, case.cfg, (False, 1), time.monotonic() + 900, {}, {},
                                   live_config=False, retry_failed_before=time.time())
    assert result['deferred'] == held and result['complete'] == 2
    assert case.read == [held + 1, held + 2]
    assert case.cursor('ocr')['turn'] <= 6


def test_drain_analyses_the_page_it_just_read(case, monkeypatch):
    _settled_pile(case, 200)
    for _ in range(2):
        case.ocr()
        case.infer()
    case.attach(201, BASE + 1)
    monkeypatch.setattr(mcs_ocr, 'DATA', str(case.root))
    monkeypatch.setattr(mcs_ocr.writer_lock, 'restart_intent_active', lambda *args, **kwargs: False)
    monkeypatch.setattr(mcs_ocr, '_reconcile_terminal_cloud_loss', lambda *args: None)
    events, infer, read = [], inference.run_pending, ocr.run_pending

    def record(name, run):
        def call(*args, **kwargs):
            result = run(*args, **kwargs)
            events.append((name, bool(result.get('done') or result.get('complete'))))
            return result
        return call

    monkeypatch.setattr(inference, 'run_pending', record('local', infer))
    monkeypatch.setattr(ocr, 'run_pending', record('ocr', read))
    result = mcs_ocr._drain_stages(case.ledger, case.cfg, (False, 1), time.monotonic() + 900, {}, {},
                                   live_config=False)
    assert result['complete'] == result['local_done'] == 1 and case.read == [201]
    at = events.index(('ocr', True))
    assert events[at + 1] == ('local', True)
    newest = case.db.execute('SELECT MAX(artifact_id) FROM artifacts WHERE kind=?', (ocr.KIND,)).fetchone()[0]
    assert case.asked == [f'attachment_ocr:{newest}:1']


@pytest.mark.parametrize('pages', [False, True], ids=['ocr', 'local'])
def test_continuous_arrivals_do_not_strand_a_deferred_history_item(case, monkeypatch, pages):
    for aid in (1, 2):
        case.attach(aid, BASE)
    if pages:
        first, second = case.text(1), case.text(2)
        scan, completed, name = case.infer, case.asked, 'inference_local'
    else:
        first, second = 1, 2
        scan, completed, name = case.ocr, case.read, 'ocr'
    # The priority scan has passed the first row in OCR, and sees newest results first in local.
    position = {'after': 0, 'turn': 1, 'offset': 0 if pages else 2, 'page': 0, 'priority_page': 0}
    case.path(name).write_text(json.dumps(position))
    with monkeypatch.context() as refused:
        if pages:
            refused.setattr(inference, '_save', lambda *args, **kwargs: False)
        else:
            refused.setattr(ocr, '_settle', lambda *args, **kwargs: False)
        assert scan()['deferred'] == 1 and not completed
    end = case.cursor(name)['history_end']
    for call in range(10):
        for aid in range(3 + 3 * call, 6 + 3 * call):
            case.attach(aid, BASE + aid)
            if pages:
                case.text(aid)
        scan()
        if call < 3:
            assert case.cursor(name)['history_end'] == end
    assert completed[1] == second and completed[3] == first
    assert len(completed) == len(set(completed)) == 10
    assert case.cursor(name)['history_end'] > end


@pytest.mark.parametrize('end', [None, True, -1, 0, '2', 2**63])
@pytest.mark.parametrize('pages', [False, True], ids=['ocr', 'local'])
def test_invalid_history_end_keeps_the_existing_scan_position(case, end, pages):
    case.attach(1, BASE)
    case.attach(2, BASE)
    position = {'after': 1, 'offset': 0, 'turn': 1, 'page': 0, 'priority_page': 0, 'history_end': end}
    if pages:
        position['after'] = int(case.text(1).split(':')[1]) + 1
        second = case.text(2)
        case.path('inference_local').write_text(json.dumps(position))
        assert case.infer()['done'] == 1 and case.asked == [second]
    else:
        case.path('ocr').write_text(json.dumps(position))
        assert case.ocr()['complete'] == 1 and case.read == [2]


def test_local_history_resumes_inside_the_last_document(case):
    case.attach(1, BASE)
    key = case.text(1)
    aid = int(key.split(':')[1])
    doc = json.loads(case.db.execute('SELECT content FROM artifacts WHERE artifact_id=?', (aid,)).fetchone()[0])
    doc['pages'].append({**_pages('合成の二枚目です。')[0], 'page': 2})
    doc['text_hash'] = ocr._hash(json.dumps(doc['pages'], ensure_ascii=False, sort_keys=True))
    with case.db:
        case.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(doc), aid))
    case.path('inference_local').write_text(json.dumps({'turn': 1, 'after': aid, 'page': 1, 'history_end': aid}))
    case.attach(2, BASE + 1)
    case.text(2)
    assert case.infer()['done'] == 1 and case.asked == [f'attachment_ocr:{aid}:2']
