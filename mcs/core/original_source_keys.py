"""Validate external original-source keys and bind their retained source occurrences."""
import re

from karte_summary_queries import karte_source_record, stored_karte_meta
from mcs_util import loads_dict, payload_hash, positive


def parse(value):
    if not isinstance(value, str):
        raise ValueError('original_source_key_invalid')
    match = re.fullmatch(r'(karte|attachment_ocr):([1-9][0-9]{0,18})(?::([1-9][0-9]{0,18}))?', value)
    if match is None:
        raise ValueError('original_source_key_invalid')
    kind, artifact, page = match.groups()
    artifact, page = int(artifact), int(page) if page is not None else None
    if artifact >= 2**63 or (kind == 'karte') != (page is None) or page is not None and page > 30:
        raise ValueError('original_source_key_invalid')
    return kind, artifact, page


def valid(value):
    try:
        parse(value)
        return True
    except ValueError:
        return False


def _original_row(db, pid, artifact, kind):
    return db.execute('SELECT artifact_id,project_id,message_id,meta,created_at,kind,model,'
                      'CASE WHEN length(content)<=4194304 THEN content END AS content '
                      'FROM artifacts WHERE artifact_id=? AND project_id=? AND kind=?',
                      (artifact, pid, kind)).fetchone()


def _karte_original(db, pid, artifact):
    """Read content and its immutable karte ID from the same retained occurrence."""
    row = _original_row(db, pid, artifact, 'karte_summary')
    meta = stored_karte_meta(row['meta']) if row else None
    if meta is None:
        return None, None
    return karte_source_record(row, pid), meta['karte_id']


def source(db, pid, key):
    if not positive(pid):
        return None
    kind, artifact, page = parse(key)
    if kind == 'karte':
        return _karte_original(db, pid, artifact)[0]
    from mcs_queries import _pinned_ocr_document
    document = _pinned_ocr_document(db, pid, artifact)
    if document is not None:
        return _page_source(db, pid, key, artifact, page, document, document['_recorded_at'])
    row = _original_row(db, pid, artifact, 'attachment_ocr_v1')
    if row is None:
        return None
    from attachment_ocr import current
    raw = loads_dict(row['content']) or {}
    document = current(db, raw.get('attachment_id'), project_id=pid)
    return _page_source(db, pid, key, artifact, page, document, row['created_at'])


def _page_source(db, pid, key, artifact, page, document, created_at):
    if document is None or document['artifact_id'] != artifact or page > len(document['pages']):
        return None
    parent = db.execute('SELECT * FROM messages WHERE project_id=? AND message_id=?',
                        (pid, document['message_id'])).fetchone()
    attachment = db.execute('SELECT * FROM attachments WHERE attachment_id=?',
                            (document['attachment_id'],)).fetchone()
    if parent is None or attachment is None:
        return None
    parent, attachment = dict(parent), dict(attachment)
    entry = document['pages'][page - 1]
    # Parent availability and ownership are guarded above; its chat edits are not OCR inputs.
    binding = payload_hash(['attachment-ocr-source/v2', pid, artifact, page, entry['text_hash'],
        document['runtime_contract'], document.get('text_hash'),
        [attachment.get(k) for k in ('attachment_id', 'message_id', 'sha256', 'bytes')]])
    return {'message_id': 0, 'source_key': key, 'parent_message_id': parent['message_id'],
            'parent_id': None, 'project_id': pid, 'source': 'attachment_ocr', 'source_kind': 'attachment_ocr',
            'source_artifact_id': artifact, 'artifact_id': artifact, 'attachment_id': document['attachment_id'],
            'page': page, 'text_hash': entry['text_hash'], 'content_hash': entry['text_hash'],
            'runtime_contract': document['runtime_contract'], 'body_text': entry['text'],
            'body_length': len(entry['text']), 'body_state': 'full', 'empty': not entry['text'].strip(),
            'sender_id': None, 'sender_name': None, 'posted_at': None, 'posted_at_ts': None,
            'first_seen': created_at, '_source_binding': binding, 'historical': False,
            'original_available': document['original_available']}


def binding(db, pid, key):
    if not positive(pid):
        return None
    kind, artifact, _ = parse(key)
    if kind == 'karte':
        record, karte_id = _karte_original(db, pid, artifact)
        if record is None:
            return None
        return payload_hash(['karte-source/v1', pid, artifact, record['content_hash'], karte_id])
    record = source(db, pid, key)
    return record['_source_binding'] if record is not None else None
