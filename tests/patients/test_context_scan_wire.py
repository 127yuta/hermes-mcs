"""Synthetic: the sentence-reference scan wire (scan generation 5).

The model reads numbered sentences and names the ones each new fact covers, so its
answer no longer copies the source; every answer is bounded, a stopped answer is
re-planned with half the sentences down to one, and that one is a recorded gap."""
import json

import pytest

import patient_context_plan as plan
import patient_context_quality_controller as controller
import patient_context_refresh as context_refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_scan
from test_patient_context_refresh import CFG, finish, runtime as runtime, seed, step

__all__ = ['runtime']

BODY = ('生活環境: 合成の住居は二階建て。階段に手すりがない。\n'
        '服薬: 合成の家族が朝に薬を渡す！夜は本人が飲む？\n'
        '予定: 来週に合成の訪問を追加。')


def _source(body=BODY, items=()):
    return {'body_text': body, 'items': list(items), 'content_hash': 'x', 'project_id': 1,
            'message_id': 1, 'source': 'test'}


def _bounded(schema, path='$'):
    """Paths of strings or arrays in ``schema`` that a grammar would leave unbounded."""
    loose = []
    kind = schema.get('type')
    if kind == 'string' and 'enum' not in schema and 'maxLength' not in schema:
        loose.append(path)
    if kind == 'array':
        if 'maxItems' not in schema:
            loose.append(path)
        loose += _bounded(schema['items'], path + '[]')
    if kind == 'object':
        assert schema.get('additionalProperties') is False, path
        for key, sub in schema['properties'].items():
            loose += _bounded(sub, f'{path}.{key}')
    return loose


@pytest.mark.parametrize('units', [1, 2, 7, 64])
def test_every_answer_field_is_bounded(units):
    schema = plan.scan_response_schema(units)
    assert _bounded(schema) == []
    item = schema['properties']['new']['items']
    assert item['properties']['u']['items']['enum'] == list(range(units))
    assert schema['properties']['new']['maxItems'] == plan.answer_item_cap(units)
    assert 'uniqueItems' not in json.dumps(schema) and 'minItems' not in json.dumps(schema)


def test_one_sentence_worst_answer_fits_the_completion_budget():
    # Every key at its longest, every list full, every value at its length limit.
    assert plan.answer_worst_tokens(1) <= plan.LOCAL_COMPLETION_TOKENS
    # The cap grows with the sentences only up to the per-call bound.
    assert plan.answer_item_cap(1) < plan.answer_item_cap(4)
    assert plan.answer_item_cap(10 ** 6) == plan.answer_item_cap(10 ** 7)


@pytest.mark.parametrize('chunk', [
    BODY,
    '見出し\n\n合成の記録。続く文。',
    '句読点のない合成の長い行' * 160,  # about 2000 characters on one line
    '末尾が改行。\n',
    '',
])
def test_sentences_partition_the_chunk(chunk):
    units = plan.scan_units(chunk)
    assert ''.join(units) == chunk
    assert all(units) and all(len(unit) <= 400 for unit in units)
    if len(chunk) > 400:
        assert len(units) > 1


def test_each_split_level_halves_the_sentences_and_keeps_the_text():
    body = '。'.join(f'合成の記録{i}' for i in range(40)) + '。'
    sizes = []
    for level in range(plan.MAX_SCAN_SPLIT + 1):
        chunks = plan.scan_chunks(body, level)
        assert ''.join(chunks) == body
        sizes.append(max(len(plan.scan_units(chunk)) for chunk in chunks))
    assert sizes[0] == 40 and sizes[1] == 32 and sizes[2] == 16
    assert sizes[-1] == 1
    assert all(later <= earlier for earlier, later in zip(sizes, sizes[1:]))


def test_answer_names_sentences_and_is_restored_to_quotes():
    units = plan.scan_units(BODY)
    answer = {'new': [
        {'u': [1], 'category': 'living', 'subject': 'patient', 'details': []},
        {'u': [2, 3], 'category': 'medication_management', 'subject': 'family',
         'details': [{'key': 'medication_manager', 'value': '合成の家族'}]},
    ]}
    quoted, capped, echo, cut, origin = plan.scan_answer(answer, units, [])
    first, second = quoted['patient_context']
    assert first['text'] == first['evidence'] == units[1].strip()
    assert second['evidence'] == ''.join(units[2:4]).strip()
    assert second['details'] == [{'key': 'medication_manager', 'value': '合成の家族',
                                  'evidence': second['evidence']}]
    assert (capped, echo, cut, origin) == (False, 0, 0, [0, 1])


def test_known_and_repeated_items_are_counted_and_dropped():
    units = plan.scan_units(BODY)
    known = [{'category': 'living', 'subject': 'patient', 'evidence': units[1].strip(), 'details': []}]
    assert plan.known_units(known, units) == [[1, 'living', 'patient', []]]
    with_detail = [{'category': 'medication_management', 'subject': 'patient',
                    'evidence': units[2].strip(),
                    'details': [{'key': 'drug_name', 'value': '薬'}]}]
    assert plan.known_units(with_detail, units) == [[2, 'medication_management', 'patient', [['drug_name', '薬']]]]
    assert '同じkeyでも未出の値は返す。' in plan.SCAN_INSTRUCTION
    row = {'u': [1], 'category': 'living', 'subject': 'patient', 'details': []}
    other = {'u': [0], 'category': 'living', 'subject': 'patient', 'details': []}
    quoted, _, echo, _, origin = plan.scan_answer({'new': [row, other, other]}, units, known)
    assert echo == 2 and origin == [1]
    assert [item['evidence'] for item in quoted['patient_context']] == [units[0].strip()]
    # A known quote under another category, or with a new detail, is new.
    novel = {**row, 'details': [{'key': 'medication_manager', 'value': '合成'}]}
    quoted, _, echo, _, _ = plan.scan_answer(
        {'new': [{**row, 'category': 'care_team'}, novel]}, units, known)
    assert echo == 0 and len(quoted['patient_context']) == 2


@pytest.mark.parametrize("variant", ["居室は101号。", "居室は １０１号。"])
def test_known_quote_belongs_only_to_its_source_position_across_chunks(variant):
    quote = "居室は１０１号。"
    body = "本人の状況。" + quote + "\n\n" + "合成の記録。" * 520 + "\n\n家族の状況。" + variant
    item = {"category": "living", "subject": "patient", "text": quote, "evidence": quote}
    source = _source(body, [item])
    requests = []

    def empty(payload):
        requests.append(payload)
        return {"new": []}

    saved, facts = {}, []
    for _ in plan.scan_chunks(body):
        previous = saved
        saved = patient_context_scan.scan_source(source, previous, "w", answer_for=empty, clock=lambda: 1)
        facts.extend(saved["facts"])
    assert saved["complete"] and len(requests) > 1
    assert requests[0]["known"] == [[1, "living", "patient", []]]
    assert all(not payload["known"] for payload in requests[1:])
    assert facts == plan.source_facts(source, [item], workday_id="w", discovery="new_report", found_at=1)
    assert len(facts) == 1 and facts[0]["evidence_span"] == [body.index(quote), body.index(quote) + len(quote)]

    # A real answer at the other position still has its own subject, span and ID.
    def family(payload):
        index = next(i for i, text in payload["units"] if text.strip() == variant)
        return {"new": [{"u": [index], "category": "living", "subject": "family", "details": []}]}

    retried = patient_context_scan.scan_source(source, previous, "w", answer_for=family, clock=lambda: 2)
    fact, = retried["facts"]
    assert fact["reported_subject"] == "family" and fact["id"] != facts[0]["id"]
    assert fact["evidence_span"] == [body.index(variant), len(body)]
    assert plan.validated_source_facts(source, [fact]) == [fact]


@pytest.mark.parametrize("ambiguous", [False, True])
def test_split_does_not_reassign_a_crossing_or_ambiguous_original(ambiguous):
    quote = "合成の記述。"
    body = quote * 2
    evidence = quote if ambiguous else body
    item = {"category": "living", "subject": "patient", "text": evidence, "evidence": evidence}
    source = _source(body, [item])

    def answer(payload):
        if len(payload["units"]) > 1:
            raise ValueError("patient_context_length_stop")
        assert not payload["known"]
        return {"new": []}

    def step(saved):
        return patient_context_scan.scan_source(source, saved, "w", answer_for=answer, clock=lambda: 1)

    split = step({})
    first = step(split)
    last = step(first)
    assert not split["complete"] and first["chunk_span"] == [0, len(quote)]
    assert last["complete"] and last["facts"] == [] and step(first) == last
    if ambiguous:
        assert first["facts"] == []
    else:
        fact, = first["facts"]
        assert fact["evidence_span"] == [0, len(body)] and fact["discovery"] == "new_report"
        assert plan.validated_source_facts(source, [fact]) == [fact]


def test_known_item_quoting_part_of_a_sentence_is_an_echo_of_that_sentence():
    units = plan.scan_units(BODY)
    # LLM-extracted evidence may quote most of a sentence but not all of it (rule extraction quotes
    # a whole section with subject unspecified, so it is not this shape); a quote of most of the
    # sentence the model is told is known makes an answer of that sentence an echo.
    fragment = {'category': 'living', 'subject': 'patient', 'evidence': '階段に手すりがない',
                'details': []}
    assert plan.known_units([fragment], units) == [[1, 'living', 'patient', []]]
    row = {'u': [1], 'category': 'living', 'subject': 'patient', 'details': []}
    quoted, _, echo, _, _ = plan.scan_answer({'new': [row]}, units, [fragment])
    assert echo == 1 and quoted == {'patient_context': []}
    # Another subject at the same sentence, or a quote reaching into the next sentence, is new.
    for other in ({**row, 'subject': 'family'}, {**row, 'u': [1, 2]}):
        quoted, _, echo, _, _ = plan.scan_answer({'new': [other]}, units, [fragment])
        assert echo == 0 and len(quoted['patient_context']) == 1


def test_known_quote_of_one_fact_in_a_sentence_leaves_the_other_fact_new():
    sentence = '独居で、浴室に手すりがない。'
    units = plan.scan_units(sentence)
    # The known item quotes only one of the sentence's two facts of the same category and subject.
    alone = {'category': 'living', 'subject': 'patient', 'evidence': '独居', 'details': []}
    assert plan.known_units([alone], units) == [[0, 'living', 'patient', []]]
    row = {'u': [0], 'category': 'living', 'subject': 'patient', 'details': []}
    quoted, _, echo, _, origin = plan.scan_answer({'new': [row]}, units, [alone])
    assert echo == 0 and origin == [0]
    assert [item['evidence'] for item in quoted['patient_context']] == [sentence]


def test_known_quote_range_ignores_spaces_around_the_quote():
    units = plan.scan_units(BODY)
    # The newline after the quote starts the next sentence; the quote covers only sentence 3.
    known = {'category': 'medication_management', 'subject': 'patient',
             'evidence': units[3].strip() + '\n', 'details': []}
    assert units[4].startswith('\n')
    row = {'u': [3], 'category': 'medication_management', 'subject': 'patient', 'details': []}
    quoted, _, echo, _, _ = plan.scan_answer({'new': [row]}, units, [known])
    assert echo == 1 and quoted == {'patient_context': []}


def test_answer_naming_a_trailing_space_only_sentence_still_restates_the_known_item():
    body = '生活環境: 合成の住居は二階建て。\n'
    units = plan.scan_units(body)
    assert not units[-1].strip()
    # The trailing line break is its own sentence; naming it restores the same stripped quote.
    known = {'category': 'living', 'subject': 'patient', 'evidence': units[0], 'details': []}
    for refs in ([0], [0, len(units) - 1]):
        row = {'u': refs, 'category': 'living', 'subject': 'patient', 'details': []}
        quoted, _, echo, _, _ = plan.scan_answer({'new': [row]}, units, [known])
        assert echo == 1 and quoted == {'patient_context': []}


def test_trimming_space_only_ends_keeps_the_sentences_between_them():
    units = plan.scan_units('A。B。\n')
    assert units == ['A。', 'B。', '\n']
    # The answer names sentences 0 to 2; trimming the trailing break leaves 0 to 1, not 0 alone.
    known = {'category': 'living', 'subject': 'patient', 'evidence': 'A。', 'details': []}
    row = {'u': [0, 2], 'category': 'living', 'subject': 'patient', 'details': []}
    quoted, _, echo, _, _ = plan.scan_answer({'new': [row]}, units, [known])
    assert echo == 0 and len(quoted['patient_context']) == 1


def test_refused_item_is_named_by_its_index_in_the_models_answer():
    """A check of the answer index a refusal names; it also held before the echo matching changed."""
    body = '合成の管理者が服薬を支援。'
    supported = {'u': [0], 'category': 'medication_management', 'subject': 'patient',
                 'details': [{'key': 'medication_manager', 'value': '合成の管理者'}]}
    unsupported = {'u': [0], 'category': 'living', 'subject': 'patient',
                   'details': [{'key': 'value', 'value': '原文に無い値'}]}
    answers = []

    def answer(payload):
        answers.append(payload)
        return {'new': [supported] if 'rejected' in payload else [supported, supported, unsupported]}

    saved = patient_context_scan.scan_source(_source(body), {}, 'w', answer_for=answer, clock=lambda: 1)
    # The repeat is dropped before the checks, so the refused item keeps its answer index.
    assert len(answers) == 2 and answers[1]['rejected'] == [
        {'index': 2, 'reason': 'details_not_in_quote'}]
    assert saved['complete'] and saved['repairs'] == 1
    assert [fact['category'] for fact in saved['facts']] == ['medication_management']


def test_known_values_distinguish_additions_from_echoes_for_the_same_key():
    sentence = '本人の薬は一包化し、服薬カレンダーも使う。'
    details = [{'key': 'support_method', 'value': value, 'evidence': sentence}
               for value in ('一包化', '服薬カレンダー')]
    item = {'category': 'medication_management', 'subject': 'patient', 'text': sentence,
            'evidence': sentence, 'details': details[:1]}
    calls = []

    def answer(payload):
        calls.append(payload['known'])
        return {'new': [{'u': [0], 'category': item['category'], 'subject': 'patient',
                         'details': [{'key': 'support_method', 'value': '服薬カレンダー'}]}]}

    for known in (item, {**item, 'details': details[::-1]}):
        saved = patient_context_scan.scan_source(_source(sentence, [known]), {}, 'w',
                                                 answer_for=answer, clock=lambda: 1)
        assert {d['value'] for fact in saved['facts'] for d in fact['details']} == {'一包化', '服薬カレンダー'}
        assert saved.get('echo', 0) == len(known['details']) - 1
    assert calls[0][0][3] == [['support_method', '一包化']]
    assert calls[1][0][3] == [['support_method', '一包化'], ['support_method', '服薬カレンダー']]


def test_oversize_scan_prompt_replans_but_never_drops_a_single_sentence():
    def refuse(payload):
        raise ValueError('patient_context_prompt_capacity')

    saved = patient_context_scan.scan_source(_source(), {}, 'w', answer_for=refuse, clock=lambda: 1)
    assert saved['split'] == 1 and not saved['complete']
    with pytest.raises(ValueError, match='patient_context_prompt_capacity'):
        patient_context_scan.scan_source(_source('合成の一文。'), {}, 'w', answer_for=refuse, clock=lambda: 1)


def test_clipped_value_replans_and_marks_only_the_unsplittable_sentence():
    full = 'あ' * 24
    sentence = '合成の家族が' + full + 'に保管。'
    answer = {'new': [{'u': [0], 'category': 'medication_management', 'subject': 'family',
                       'details': [{'key': 'storage_place', 'value': full},
                                   {'key': 'medication_manager', 'value': '合成の家族'}]}]}

    def scan(body):
        return patient_context_scan.scan_source(_source(body), {}, 'w', answer_for=lambda _: answer,
                                                clock=lambda: 1)

    split = scan(sentence + '別の文。')
    assert not split['complete'] and split['split'] == 1 and not sources._scan_dropped(split)
    single = scan(sentence)
    assert single['detail_cut'] == single['dropped']['truncated'] == sources._scan_dropped(single) == 1
    assert [d['value'] for d in single['facts'][0]['details']] == ['合成の家族']


def test_value_at_its_limit_is_left_out_and_counted():
    units = plan.scan_units(BODY)
    full = 'x' * 24
    answer = {'new': [{'u': [3], 'category': 'medication_management', 'subject': 'family',
                       'details': [{'key': 'medication_manager', 'value': full},
                                   {'key': 'medication_manager', 'value': '合成の家族'}]}]}
    quoted, _, _, cut, _ = plan.scan_answer(answer, units, [])
    assert cut == 1
    assert [d['value'] for d in quoted['patient_context'][0]['details']] == ['合成の家族']


@pytest.mark.parametrize('row', [
    {'u': [9], 'category': 'living', 'subject': 'patient', 'details': []},
    {'u': [2, 1], 'category': 'living', 'subject': 'patient', 'details': []},
    {'u': [], 'category': 'living', 'subject': 'patient', 'details': []},
    {'u': [True], 'category': 'living', 'subject': 'patient', 'details': []},
    {'u': [0], 'category': 'unknown', 'subject': 'patient', 'details': []},
    {'u': [0], 'category': 'living', 'subject': 'someone', 'details': []},
    {'u': [0], 'category': 'living', 'subject': 'patient', 'details': [{'key': [], 'value': 'a'}]},
    {'u': [0], 'category': 'living', 'subject': 'patient', 'details': [], 'text': 'copied'},
    'not an item',
])
def test_wrong_rows_become_invalid_items(row):
    quoted, *_ = plan.scan_answer({'new': [row]}, plan.scan_units(BODY), [])
    assert quoted == {'patient_context': [None]}


@pytest.mark.parametrize('answer', [{'patient_context': []}, {'new': {}}, [], 'text'])
def test_other_answer_shapes_are_invalid(answer):
    quoted, capped, *_ = plan.scan_answer(answer, plan.scan_units(BODY), [])
    assert quoted == {'invalid': answer} and capped is False


def test_answer_at_its_item_cap_is_a_stopped_answer():
    units = plan.scan_units(BODY)
    rows = [{'u': [0], 'category': 'living', 'subject': 'patient',
             'details': [{'key': 'medication_manager', 'value': str(n)}]}
            for n in range(plan.answer_item_cap(len(units)))]
    assert plan.scan_answer({'new': rows}, units, [])[1] is True
    assert plan.scan_answer({'new': rows[:-1]}, units, [])[1] is False


def _payload(body):
    units = plan.scan_units(body)
    return {'instruction': plan.SCAN_INSTRUCTION, **plan.scan_schema(), 'known': [],
            'units': [[i, text] for i, text in enumerate(units)]}


@pytest.mark.parametrize('error', [
    {'message': 'model name is too long'},
    {'message': 'input token count exceeds maximum of 60000 tokens per minute'},
    {'code': 'rate_limit_exceeded', 'message': 'rate limit for structured output'},
    {'message': 'You exceeded your current quota. The request used structured output.'},
    {'message': 'Structured output requests: you exceeded your current quota.'},
    {'code': 'model_not_found', 'message': 'structured output unavailable'},
])
def test_scan_does_not_resend_or_forget_schema_for_a_model_or_rate_refusal(monkeypatch, error):
    llm = context_refresh.local_llm
    endpoint = ('http://127.0.0.1:8080', 'synthetic')
    entry = ('schema', state.time.monotonic())
    sent = []

    def request(endpoint, method, body, timeout, deadline):
        sent.append(body.get('response_format', {}).get('type'))
        return 422, {}, json.dumps({'error': error}).encode()

    monkeypatch.setattr(controller, '_FORMAT_MODES', {endpoint: entry})
    monkeypatch.setattr(llm, 'resolve', lambda cfg: endpoint)
    monkeypatch.setattr(llm, 'bounded_request', request)
    monkeypatch.setattr(llm, 'admission_enabled', lambda: False)
    with pytest.raises(ValueError, match='patient_context_incomplete_response'):
        controller._scan({}, _source(), {}, 'w', state.time.monotonic() + 600, lambda: True, comparison=True)
    assert sent == ['json_schema']
    assert controller._FORMAT_MODES[endpoint] == entry


def test_fixed_part_is_the_same_bytes_for_every_chunk():
    one, other = _payload(BODY), {**_payload('合成の別の記録。'), 'known': [[0, 'living']]}
    system, user, identity = plan.scan_wire(one)
    assert system == plan.scan_wire(other)[0]
    assert '合成' not in system and set(json.loads(user)) == {'known', 'units'}
    assert identity == json.dumps(one, ensure_ascii=False)


def test_ask_sends_the_fixed_part_as_system_and_bounds_the_answer(monkeypatch):
    sent = []

    def request(endpoint, method, body, timeout, deadline):
        sent.append(body)
        return 200, {}, json.dumps({'choices': [{'message': {'content': '{"new": []}'},
                                                 'finish_reason': 'stop'}]}).encode()

    endpoint = ('http://127.0.0.1:8080', 'synthetic')
    monkeypatch.setattr(context_refresh.local_llm, 'bounded_request', request)
    monkeypatch.setattr(context_refresh.local_llm, 'admission_enabled', lambda: False)
    monkeypatch.setattr(context_refresh.local_llm, 'resolve', lambda cfg: endpoint)
    monkeypatch.setitem(controller._FORMAT_MODES, endpoint,
                        ('schema', state.time.monotonic()))
    calls = []
    payload = _payload(BODY)
    answer = controller._ask({}, payload, state.time.monotonic() + 600, lambda: True,
                             call_metrics=calls)
    assert answer == {'new': []}
    system, user, _ = plan.scan_wire(payload)
    assert len(sent) == 1
    messages = sent[0]['messages']
    assert messages == [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]
    assert sent[0]['response_format']['json_schema']['schema'] == \
        plan.scan_response_schema(len(payload['units']))
    assert sent[0]['max_tokens'] == plan.LOCAL_COMPLETION_TOKENS
    # The call record carries timings and counts, never the request or the answer.
    assert calls and '合成' not in json.dumps(calls, ensure_ascii=False)


@pytest.mark.parametrize('expired', [True, False])
def test_scan_body_refusal_preserves_probe_expiry(monkeypatch, expired):
    llm = context_refresh.local_llm
    endpoint = ('http://127.0.0.1:8080', 'synthetic')
    memory, sent = {}, []
    real_probe = llm.probe_format_cached

    def probe(url, model, schema, **kwargs):
        if sent:
            return real_probe(url, model, schema, **kwargs)
        # Model the shared adapter's two object verdicts: a fallback for
        # this call only, or a confirmed refusal of the schema format.
        sent.append('initial probe')
        kwargs['memory'][(url, model)] = ('object', -float('inf') if expired else state.time.monotonic())
        return 'object'

    def request(endpoint, method, body, timeout, deadline):
        if method == 'GET':
            return 200, {}, b'[]'
        fmt = body.get('response_format', {}).get('type', 'plain')
        probing = body['max_tokens'] == 20
        sent.append(('probe' if probing else 'body', fmt))
        if fmt == 'json_object':
            return 422, {}, b'{"error":{"message":"unsupported response_format"}}'
        text = '{"probe":"schema"}' if probing else '{"new":[]}'
        return 200, {}, json.dumps({'choices': [{'message': {'content': text},
                                                 'finish_reason': 'stop'}]}).encode()

    monkeypatch.setattr(controller, '_FORMAT_MODES', memory)
    monkeypatch.setattr(llm, 'probe_format_cached', probe)
    monkeypatch.setattr(llm, 'bounded_request', request)
    monkeypatch.setattr(llm, 'admission_enabled', lambda: False)
    monkeypatch.setattr(llm, 'resolve', lambda cfg: endpoint)
    for _ in range(2):
        result = controller._scan({}, _source(), {}, 'w', state.time.monotonic() + 600,
                                  lambda: True, comparison=True)
        assert result['complete']
    expected = [('probe', 'json_schema'), ('body', 'json_schema')] if expired else [('body', 'plain')]
    assert sent == ['initial probe', ('body', 'json_object'), ('body', 'plain'), *expected]


def test_a_stopping_answer_splits_to_single_sentences_and_records_gaps():
    source = _source()
    sentences = len(plan.scan_units(BODY))
    requests = []

    def always_stops(payload):
        requests.append(plan.scan_wire(payload)[:2])
        raise ValueError('patient_context_length_stop')

    saved = {}
    for _ in range(4 * sentences + plan.MAX_SCAN_SPLIT):
        saved = patient_context_scan.scan_source(source, saved, 'w', answer_for=always_stops,
                                                 clock=lambda: 1)
        if saved['complete']:
            break
    else:
        pytest.fail('a stopping answer never finished the source')
    # No request is sent twice; every sentence that still stopped alone is a recorded gap.
    assert len(set(requests)) == len(requests)
    assert saved['dropped']['truncated'] == sentences
    assert saved['facts'] == []
    assert all(len(json.loads(user)['units']) == 1 for _, user in requests[-sentences:])


def test_capped_answer_is_replanned_finer_before_anything_is_kept():
    source = _source()
    calls = []

    def full_then_one(payload):
        calls.append(len(payload['units']))
        units = len(payload['units'])
        row = {'u': [0], 'category': 'living', 'subject': 'patient', 'details': []}
        if units > 1:
            return {'new': [{**row, 'details': [{'key': 'medication_manager', 'value': str(n)}]}
                            for n in range(plan.answer_item_cap(units))]}
        return {'new': [row]}

    first = patient_context_scan.scan_source(source, {}, 'w', answer_for=full_then_one,
                                             clock=lambda: 1)
    assert first['complete'] is False and first['split'] == 1 and first['facts'] == []


def test_full_detail_array_replans_then_keeps_grounded_details_with_a_gap():
    sentence = '合成の家族が居間で朝に薬を渡す。'
    details = [{'key': 'medication_manager', 'value': '合成の家族'},
               {'key': 'storage_place', 'value': '居間'},
               {'key': 'actual_frequency', 'value': '朝'}]
    row = {'u': [0], 'category': 'medication_management', 'subject': 'patient', 'details': details}
    answer = {'new': [row]}

    def scan(body):
        return patient_context_scan.scan_source(_source(body), {}, 'w', answer_for=lambda _: answer,
                                                clock=lambda: 1)

    below = {'new': [{**row, 'details': details[:-1]}]}
    assert plan.scan_answer(below, [sentence], [])[1] is False
    quoted, capped, *_ = plan.scan_answer(answer, [sentence], [])
    assert capped is True
    assert plan.scan_answer(answer, [sentence], quoted['patient_context'])[1:3] == (True, 1)
    split = scan(sentence + '別の文。')
    assert not split['complete'] and split['split'] == 1 and split['facts'] == []
    single = scan(sentence)
    assert single['dropped'] == {'unsupported': 0, 'invalid': 0, 'truncated': 1}
    assert {detail['key'] for detail in single['facts'][0]['details']} == {d['key'] for d in details}


def test_echoed_known_item_adds_no_fact_and_is_counted():
    units = plan.scan_units(BODY)
    known = {'category': 'living', 'text': units[1].strip(), 'evidence': units[1].strip(),
             'subject': 'patient', 'details': []}
    metrics = {}
    result = patient_context_scan.scan_source(
        _source(items=[known]), {}, 'w', clock=lambda: 1, metrics=metrics,
        answer_for=lambda payload: {'new': [{'u': [1], 'category': 'living',
                                             'subject': 'patient', 'details': []}]})
    assert result['complete'] and metrics['echo'] == 1 and result['echo'] == 1
    assert [fact['discovery'] for fact in result['facts']] == ['new_report']


def test_overview_without_a_facts_digest_stays_shown_after_a_new_scan_row(runtime, monkeypatch):
    led, _, _ = runtime
    seed(led, body='生活環境: 合成の住居は階段のみ。')
    seed(led, 2, body='生活環境: 合成の家族が週末に訪問。')
    finish(runtime)
    row_id, doc, meta = state._shown_row(led.db, 1)
    # As stored before overviews recorded the facts they read: only the digest of every scan row.
    meta.pop('scan_facts_sig')
    meta['scan_sig'] = state._scan_sig(led.db, 1)
    with led.db:
        led.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?', (json.dumps(meta), row_id))
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None
    monkeypatch.setattr(state, 'SCAN_GENERATION', state.SCAN_GENERATION + 1)
    monkeypatch.setattr(state, '_SCAN_CODE', state._generation_code('scan', state.SCAN_GENERATION))
    rows = state._scan_sig(led.db, 1)
    for _ in range(10):
        step(runtime)
        if state._scan_sig(led.db, 1) != rows:
            break
    else:
        pytest.fail('no scan row of the raised generation was saved')
    # A row of the raised generation does not change the digest the earlier overview was bound to.
    assert state._prior_scan_contract(state._shown(led.db, 1)[1]['contract'])
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None


@pytest.mark.parametrize('bad_group', [0, 1])
def test_only_repair_the_original_summary_group_with_its_own_answer_index(bad_group):
    source = _source('合成の管理者が服薬を支援。')
    summary = '甲' * 19000
    source['derived_summaries'] = [{'kind': 'extract_v1', 'text': summary}]
    supported = {'u': [0], 'category': 'medication_management', 'subject': 'patient',
                 'details': [{'key': 'medication_manager', 'value': '合成の管理者'}]}
    unsupported = {'u': [0], 'category': 'living', 'subject': 'patient',
                   'details': [{'key': 'value', 'value': '原文に無い値'}]}
    initial, repairs = [], []

    def answer(payload):
        assert len(json.dumps(payload, ensure_ascii=False)) <= plan.MAX_PROMPT_CHARS
        pages = payload['derived_summaries']
        if 'rejected' in payload:
            assert payload['rejected'] == [{'index': 2, 'reason': 'details_not_in_quote'}]
            repairs.extend(pages)
        else:
            initial.append(pages)
            if len(initial) - 1 == bad_group:
                return {'new': [supported, supported, unsupported]}
        return {'new': [supported]}

    saved = patient_context_scan.scan_source(source, {}, 'w', answer_for=answer, clock=lambda: 1)
    assert len(initial) == 2
    start = initial[bad_group][0]['span'][0]
    for page in repairs:
        assert page['length'] == len(summary)
        assert page['span'] == [start, start + len(page['text'])]
        start += len(page['text'])
    assert start == initial[bad_group][-1]['span'][1]
    assert saved['complete'] and saved['repairs'] == 1 and len(saved['facts']) == 1


@pytest.mark.parametrize("repair", [False, True])
def test_length_stop_on_later_summary_keeps_grounded_pages_and_reports_gap(repair):
    source = _source("合成の管理者が服薬を支援。")
    source["derived_summaries"] = [{"kind": "extract_v1", "text": "甲" * 19000}]
    good = {"u": [0], "category": "medication_management", "subject": "patient",
            "details": [{"key": "medication_manager", "value": "合成の管理者"}]}
    bad = {**good, "details": [{"key": "medication_manager", "value": "原文に無い値"}]}
    calls = []

    def answer(payload):
        start = payload["derived_summaries"][0]["span"][0]
        if repair and "rejected" not in payload:
            return {"new": [bad]}
        calls.append(start)
        if start:
            raise ValueError("patient_context_length_stop")
        return {"new": [good]}

    saved = patient_context_scan.scan_source(source, {}, "w", answer_for=answer, clock=lambda: 1)
    assert len(calls) == 2 and calls[0] == 0 and calls[1] > 0
    assert saved["complete"] and saved["dropped"]["truncated"] == 1
    assert [fact["category"] for fact in saved["facts"]] == ["medication_management"]
