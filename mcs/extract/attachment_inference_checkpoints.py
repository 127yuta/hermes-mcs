"""Resume source-bound local extraction leaves without owning writer or provider lifetimes."""
from __future__ import annotations

import copy
import json

import attachment_ocr
import attachment_extraction
import attachment_feedback
import extract_llm
import extract_quality
import extract_validation
import inference_version
from mcs_util import loads_dict, payload_hash, valid_hash
from stats_math import finite_number

KIND = 'attachment_inference_checkpoint_v1'
SCHEMA = 'attachment-local-checkpoint/v1'
REPAIR_KIND = 'attachment_local_repair_v1'
REPAIR_LIMIT = 3
_finished = ('hint_gaps_resolved', 'unresolved')


def validated_leaf(value, source, piece, *, reopen=False):
    """Validate a retained local candidate and keep the record of its finished repair decision.

    ``reopen`` returns a finished but unresolved candidate as pending, so its repair is sent again."""
    proof = extract_llm._leaf_evidence(value)
    if proof != {'providers': ['local'], 'complete': True}:
        return None
    candidate = {k: v for k, v in value.items() if k not in ('_quality_status', '_quality_result')}
    cleaned = extract_validation.validate(copy.deepcopy(candidate), source['body_text'])
    if cleaned is not None:
        for field in ('_items_dropped', '_evidence_dropped'):
            if type(candidate.get(field)) is int and candidate[field] >= 0:
                cleaned[field] = max(cleaned.get(field, 0), candidate[field])
    if (not extract_llm._response_has_required_fields(candidate) or cleaned is None
            or payload_hash(cleaned) != payload_hash(candidate)):
        return None
    state = value.get('_quality_status')
    quality = value.get('_quality_result')
    if state not in (None, 'pending', 'started'):
        return None
    if state is None:
        hints = extract_llm._rule_hints({'body_text': piece, 'posted_at': None})
        expected = extract_llm._hint_coverage(candidate, hints, piece)
        if not isinstance(quality, dict) or not extract_llm._quality_record_consistent(quality, expected):
            return None
    leaf = extract_llm._EvidenceLeaf(candidate, proof)
    if (state is not None or quality.get('state') not in _finished
            or reopen and quality['state'] == 'unresolved'):
        # An interrupted local repair can be retried; it has no paid-send uncertainty.
        # A finished one is replayed: the same page is not asked again on every visit.
        leaf['_quality_status'] = 'pending'
    else:
        leaf['_quality_result'] = quality
    return leaf


def _identity(source, cfg):
    """One OCR occurrence, extraction token and local model: leaves never cross models."""
    return {'schema': SCHEMA, 'source_key': source['source_key'],
        'source_binding': source['_source_binding'], 'contract': attachment_extraction.contract(),
        'plan': extract_llm.PLAN_VERSION, 'chunk_size': extract_llm._CHUNK_SIZE,
        'model': attachment_extraction.local_model(cfg)}


def _repair_basis(source, cfg):
    return payload_hash([_identity(source, cfg), source['_feedback_revision']])


def _repair_rows(db, source):
    """The newest unresolved-visit records of this page since its last correction."""
    return db.execute(
        "SELECT created_at, CASE WHEN typeof(content)='text' AND length(content)<=512 THEN content END, artifact_id "
        "FROM artifacts WHERE kind=? AND project_id=? AND message_id=? AND artifact_id>? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') END=? "
        "ORDER BY artifact_id DESC LIMIT ?",
        (REPAIR_KIND, source['project_id'], source['parent_message_id'], source['_feedback_revision'],
         source['source_key'], REPAIR_LIMIT)).fetchall()


def _retry_requested(rows, retry_failed_before):
    """The operator asked for failed work again after the newest record was written."""
    return (retry_failed_before is not None and bool(rows) and finite_number(rows[0][0])
            and rows[0][0] < retry_failed_before)


def _saved_after(db, source, cfg, artifact_id):
    """Whether a visit after this record saved chunk work and has not finished the page again."""
    return db.execute(
        "SELECT 1 FROM artifacts WHERE kind=? AND project_id=? AND message_id=? AND artifact_id>? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') END=? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.binding') END=? LIMIT 1",
        (KIND, source['project_id'], source['parent_message_id'], artifact_id, source['source_key'],
         payload_hash(_identity(source, cfg)))).fetchone() is not None


def repair_paused(db, source, cfg, *, retry_failed_before=None):
    """Pause when the last three recorded visits left the same finished, unresolved result for this exact page.

    A replay saves no checkpoint, so a newer one is an unfinished retry: the page stays open until it ends."""
    rows = _repair_rows(db, source)
    if len(rows) != REPAIR_LIMIT or not all(finite_number(row[0]) and row[0] >= 0 for row in rows):
        return False
    if _retry_requested(rows, retry_failed_before):
        return False
    record = loads_dict(rows[0][1])
    return (record is not None and valid_hash(record.get('outcome'))
            and record.get('basis') == _repair_basis(source, cfg)
            and all(row[1] == rows[0][1] for row in rows[1:])
            and not _saved_after(db, source, cfg, rows[0][2]))


def replayed(meta):
    """Every chunk came from a finished checkpoint. A call that was refused or had no time is not a replay."""
    chunks = meta.get('completeness')
    return (meta.get('calls') == 0 and isinstance(chunks, dict) and bool(chunks)
            and all(isinstance(entry, dict) and entry.get('state') in _finished for entry in chunks.values()))


def record_unresolved(ledger, source, cfg, document, meta, *, write):
    """Record a visit that ended with every unresolved chunk finished, whether or not it sent a repair.

    Only fingerprints are kept. Interrupted, unknown and paid calls never count."""
    proof = meta.get('_provider_evidence')
    if (not isinstance(proof, dict) or proof.get('complete') is not True or proof.get('providers') != ['local']
            or meta.get('_quality_hold')
            or not extract_llm._response_has_required_fields(document)):
        return False
    if not extract_quality.completeness_repair_exhausted(
            {inference_version.VERSION_KEY: inference_version.CURRENT_VERSION, 'integrity': meta}):
        return False
    record = {'basis': _repair_basis(source, cfg),
              'outcome': payload_hash([document, meta['completeness']])}

    def save():
        with ledger.db:
            ledger.artifact_add_tx(REPAIR_KIND, json.dumps(record), project_id=source['project_id'],
                message_id=source['parent_message_id'], meta={'source_key': source['source_key']})
        return True

    return write(save)


def local_checkpoints(ledger, source, cfg, *, write, retry_failed_before=None):
    """Bind resumable local leaves and split paths to one exact OCR occurrence.

    An operator retry newer than the page's last unresolved record reopens the unresolved leaves
    saved before it. Record the pending repair or fresh extraction at once so an interrupted retry resumes."""
    size = extract_llm._CHUNK_SIZE
    identity = _identity(source, cfg)
    records, saved_at = {}, {}
    anchor = None
    for row in ledger.db.execute("SELECT CASE WHEN typeof(content)='text' AND length(content)<=4194304 "
            "THEN content END, artifact_id, CASE WHEN json_valid(meta) THEN json_extract(meta,'$.repair_cursor') END, "
            "created_at FROM artifacts WHERE kind=? AND project_id=? AND artifact_id>? "
            "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') END=? "
            "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.binding') END=? "
            "ORDER BY artifact_id", (KIND, source['project_id'],
                                     attachment_feedback.revision(ledger.db, source['project_id'],
                                                                  source['source_key'], source['_source_binding']),
                                     source['source_key'],
                                     payload_hash(identity))):
        raw = extract_llm._provider_strict_dict(row[0])
        if not isinstance(raw, dict) or any(raw.get(k) != v for k, v in identity.items()):
            records.clear()
            anchor = None
            continue  # corrupt history cannot resurrect an earlier leaf
        key = raw.get('key')
        if not extract_llm._checkpoint_keys(key):
            records.clear()
            anchor = None
            continue
        if anchor is None:
            anchor = (row[1], loads_dict(row[2]) or {})
        records[key], saved_at[key] = raw, row[3]
    reopen = (retry_failed_before is not None
              and _retry_requested(_repair_rows(ledger.db, source), retry_failed_before))
    splits, chunks, reopened = {}, {}, {}
    for key in sorted(records, key=lambda k: (str(k).count(':'), str(k))):
        raw = records[key]
        piece = extract_llm._chunk_piece(source['body_text'], size, key, splits)
        if piece is None or raw.get('piece_hash') != attachment_ocr._hash(piece):
            continue
        if raw.get('kind') == 'split':
            smaller = raw.get('size')
            if type(smaller) is int and 1 <= smaller < len(piece):
                parts = extract_llm.plan_chunks(piece, smaller)
                if len(parts) >= 2 and ''.join(parts) == piece:
                    splits[key] = smaller
        elif raw.get('kind') == 'leaf' and isinstance(raw.get('value'), dict):
            if raw.get('value_hash') != payload_hash(raw['value']):
                continue
            again = reopen and finite_number(saved_at[key]) and saved_at[key] < retry_failed_before
            leaf = validated_leaf(extract_llm._EvidenceLeaf(raw['value'], raw.get('evidence')), source, piece,
                                  reopen=again)
            if leaf is not None:
                if again and leaf.get('_quality_status') != raw['value'].get('_quality_status'):
                    quality = raw['value'].get('_quality_result')
                    if (raw['value'].get('_quality_status') is None
                            and quality == {'state': 'unresolved', 'remaining_hint_candidates': 0}):
                        # A cached candidate with no repairable hint would just be validated again.
                        # Keep the old evidence. This marker makes only this piece uncached until
                        # a fresh leaf or split supersedes it, including after an interruption.
                        reopened[key] = {**identity, 'key': key, 'piece_hash': raw['piece_hash'], 'kind': 'retry'}
                        continue
                    reopened[key] = {**raw, 'value': dict(leaf), 'value_hash': payload_hash(dict(leaf))}
                chunks[key] = leaf

    # The first checkpoint after feedback owns a scheduling hint for this page only.
    # It carries no failed-attempt count or quality proof.
    pending = sorted((key for key, leaf in chunks.items() if leaf.get('_quality_status') == 'pending'),
                     key=lambda key: tuple(map(int, str(key).split(':'))))
    preferred = {}
    if len(pending) > 1:
        anchor_id, hint = anchor
        layout = sorted((str(key), size) for key, size in splits.items())
        basis = payload_hash([identity, layout, pending])
        pos = hint.get('next') if hint.get('basis') == basis else None
        preferred['local_repair_first'] = pending[pos if type(pos) is int and 0 <= pos < len(pending) else 0]

    def append(raws):
        with ledger.db:
            for raw in raws:
                ledger.artifact_add_tx(KIND, json.dumps(raw, ensure_ascii=False),
                    project_id=source['project_id'], message_id=source['parent_message_id'],
                    model=identity['model'],
                    meta={'source_key': source['source_key'], 'binding': payload_hash(identity)})
        return True

    if reopened and write(lambda: append(reopened.values())):
        records.update(reopened)

    def advance(key):
        hint = json.dumps({'basis': basis, 'next': (pending.index(key) + 1) % len(pending)})
        with ledger.db:
            return ledger.db.execute(
                "UPDATE artifacts SET meta=json_set(meta,'$.repair_cursor',json(?)) "
                "WHERE artifact_id=? AND kind=? AND project_id=? AND json_valid(meta) "
                "AND json_extract(meta,'$.source_key')=? AND json_extract(meta,'$.binding')=?",
                (hint, anchor_id, KIND, source['project_id'], source['source_key'], payload_hash(identity))
            ).rowcount == 1

    def store(key, value=None, smaller=None):
        piece = extract_llm._chunk_piece(source['body_text'], size, key, splits)
        if piece is None:
            return False
        raw = {**identity, 'key': key, 'piece_hash': attachment_ocr._hash(piece)}
        if smaller is not None:
            if type(smaller) is not int or not 1 <= smaller < len(piece):
                return False
            raw.update(kind='split', size=smaller)
        else:
            leaf = validated_leaf(value, source, piece)
            if leaf is None:
                return False
            raw.update(kind='leaf', value=dict(leaf), evidence=leaf.provider_evidence,
                       value_hash=payload_hash(dict(leaf)))
        if records.get(key) != raw:
            if not write(lambda: append([raw])):
                return False
            records[key] = copy.deepcopy(raw)
        if smaller is not None:
            splits[key] = smaller
            chunks.pop(key, None)
        else:
            chunks[key] = leaf
            # Rotate once per pass. A later start can be released before dispatch
            # when the remaining time falls below the repair reserve.
            if key == preferred.get('local_repair_first') and value.get('_quality_status') == 'started':
                return write(lambda: advance(key))
        return True
    return {**preferred, 'chunk_size': size, 'chunks_in': chunks, 'splits_in': splits,
            'on_chunk': lambda key, value: store(key, value),
            'on_split': lambda key, smaller: store(key, smaller=int(smaller)),
            'on_chunk_replay': lambda *args: True}
