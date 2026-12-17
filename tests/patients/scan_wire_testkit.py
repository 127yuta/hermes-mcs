"""Synthetic helpers for the sentence-reference scan wire (scan generation 2).

A fake model reads the numbered sentences of a scan request and answers by naming the
sentences that each quoted item covers, as a real model is asked to."""
import json
from itertools import accumulate

from mcs_util import locate_quote_span


def is_scan(payload):
    """Whether a decoded request is a source scan (its user part lists numbered sentences)."""
    return isinstance(payload, dict) and isinstance(payload.get('units'), list)


def scan_text(payload):
    """The chunk text a scan request covers: its sentences joined in order."""
    return ''.join(text for _, text in payload['units'])


def scan_answer(payload, items):
    """The sentence-reference answer for quoted items (``category``, ``evidence``, ``subject``,
    ``details``); each item names the first and last sentence its evidence overlaps."""
    units = [text for _, text in payload['units']]
    chunk = ''.join(units)
    starts = list(accumulate(map(len, units), initial=0))[:len(units)]
    out = []
    for item in items:
        span = locate_quote_span(chunk, item.get('evidence', item.get('text')))
        assert span is not None, 'a synthetic item must quote its scan chunk'
        first = max(i for i, start in enumerate(starts) if start <= span[0])
        last = max(i for i, start in enumerate(starts) if start < span[1])
        out.append({'u': [first] if first == last else [first, last],
                    'category': item['category'], 'subject': item.get('subject', 'unspecified'),
                    'details': [{'key': detail['key'], 'value': detail['value']}
                                for detail in item.get('details', [])]})
    return {'new': out}


def whole_chunk_answer(payload, category='living'):
    """One item quoting the whole chunk, as the long-standing synthetic model answers."""
    return {'new': [{'u': [0] if len(payload['units']) == 1 else [0, len(payload['units']) - 1],
                     'category': category, 'subject': 'unspecified', 'details': []}]}


def reply(answer, finish_reason='stop'):
    """A local transport response carrying ``answer``."""
    return {'status': 200, 'finish_reason': finish_reason, 'text': json.dumps(answer, ensure_ascii=False)}
