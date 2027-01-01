"""患者ロールアップの元になった投稿・抽出・公開状態の署名を作り、変化を検出する。"""
import codecs
import contextlib
import hashlib
import json
import math
import re
import sqlite3

import fetch_job_kinds
import inference_dependency_loss as dependency_loss
import inference_version as inference
from mcs_values import strict_json, valid_hash
import patient_context_quota as context_quota
import rollup_builder
import rollup_source_pages


# derive replaces med_ref by DELETE+INSERT, so any rewrite raises MAX(id)
# and any removal lowers COUNT: together they change on every edit (M5).
_REF_SIG_SQL = ("SELECT COUNT(*) || ':' || IFNULL(MAX(artifact_id), '') "
                "FROM artifacts WHERE kind=? AND project_id={pid}")


def _has_projection(db, project_id) -> bool:
    """Whether this patient's cached clinical values may depend on canonical projections."""
    return db.execute("SELECT 1 FROM artifacts WHERE project_id=? "
                      "AND kind IN ('canonical_projection','semantic_facts_v4') LIMIT 1",
                      (project_id,)).fetchone() is not None


def _newest_source_ts(db, project_id: int) -> float:
    """Newest source stamp dirty_projects compares to generated_at."""
    return db.execute(
        "SELECT MAX(IFNULL((SELECT MAX(created_at) FROM artifacts"
        " WHERE (project_id=:p AND kind IN ('extract_v1','extract_llm',"
        "'canonical_projection','semantic_facts_v4','karte_summary','project_metadata_v1',"
        "'loop_candidate','loop_event')) OR kind='semantic_policy'), 0),"
        " IFNULL((SELECT MAX(updated_seen) FROM messages"
        " WHERE project_id=:p), 0))", {"p": project_id}).fetchone()[0]


def _message_source_signature(db, project_id, now, *, deadline=None, shared=None, dependency_signature=None):
    """Rollup inputs and deletion heuristic, excluding mere message observation time.

    ``shared`` carries verified schemas between patients read on one snapshot."""
    rollup_source_pages._check_deadline(deadline)
    with rollup_source_pages._freshness_snapshot(db):
        try:
            value = _message_source_signature_snapshot(db, project_id, now, deadline=deadline, shared=shared,
                                                       dependency_signature=dependency_signature)
            rollup_source_pages._check_deadline(deadline)
            return value
        except sqlite3.Error as error:
            if rollup_builder._invalid_sqlite_text(error):
                raise rollup_builder.RollupSourceUnverified('rollup_source_utf8_unverified') from None
            raise


def _verify_artifact_schema(db):
    """Require the artifact layout whose rows incremental blob reads can address."""
    # Incremental blobs address SQLite rowids, so reject an unexpected schema
    # rather than hash a different occurrence. Preserve the existing TEXT
    # conversion contract for the supported sqlite3 text factories.
    def schema_text(value):
        try:
            return value.decode('utf-8') if isinstance(value, bytes) else value
        except UnicodeError:
            raise rollup_builder.RollupSourceUnverified('rollup_artifact_schema_unverified') from None

    encoding = db.execute('PRAGMA encoding').fetchone()
    if (not encoding or not isinstance(schema_text(encoding[0]), str)
            or schema_text(encoding[0]).upper() != 'UTF-8'):
        raise rollup_builder.RollupSourceUnverified('rollup_encoding_unverified')
    columns = {schema_text(row[1]): row for row in db.execute('PRAGMA table_info(artifacts)')}
    if (not {'artifact_id', 'content', 'model', 'meta'} <= columns.keys() or '_rowid_' in columns
            or schema_text(columns['artifact_id'][2]).upper() != 'INTEGER'
            or columns['artifact_id'][5] != 1
            or sum(bool(row[5]) for row in columns.values()) != 1):
        raise rollup_builder.RollupSourceUnverified('rollup_artifact_schema_unverified')
    schema = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='artifacts'").fetchone()
    definition = schema_text(schema[0]) if schema else None
    if (not isinstance(definition, str)
            or re.search(r'\bWITHOUT\s+ROWID\b', definition, re.IGNORECASE)):
        raise rollup_builder.RollupSourceUnverified('rollup_artifact_rowid_unverified')


def _inline_blob_sql(column_expr: str) -> str:
    """SQL snippet returning typeof, octet_length, and inline bytes up to 32 KiB."""
    return (f"typeof({column_expr}),octet_length({column_expr}),"
            f"CASE WHEN typeof({column_expr}) NOT IN ('text','blob') THEN {column_expr} "
            f"WHEN octet_length({column_expr})<=32768 THEN CAST({column_expr} AS BLOB) END")


def _hash_sqlite_bytes(db, table, field, rowid, size, inline, digest, *,
                       verify_utf8, encoding_error, truncated_error,
                       unavailable_error, deadline=None):
    """Feed one TEXT/BLOB column into ``digest`` from inline bytes or incremental blobopen."""
    if not callable(getattr(db, 'blobopen', None)):
        raise rollup_builder.RollupSourceUnverified(unavailable_error)
    if size is not None and (type(size) is not int or size < 0):
        raise rollup_builder.RollupSourceUnverified(unavailable_error)
    if inline is not None:
        if size is None or not isinstance(inline, bytes) or len(inline) != size:
            raise rollup_builder.RollupSourceUnverified(truncated_error)
        if verify_utf8:
            try:
                inline.decode('utf-8', 'strict')
            except UnicodeError:
                if encoding_error is None:
                    raise
                raise rollup_builder.RollupSourceUnverified(encoding_error) from None
        digest.update(inline)
        return
    decoder = codecs.getincrementaldecoder('utf-8')('strict') if verify_utf8 else None
    try:
        with db.blobopen(table, field, rowid, readonly=True) as blob:
            if size is None:
                while chunk := blob.read(32768):
                    rollup_source_pages._check_deadline(deadline)
                    if decoder is not None:
                        decoder.decode(chunk, final=False)
                    digest.update(chunk)
            else:
                remaining = size
                while remaining:
                    rollup_source_pages._check_deadline(deadline)
                    chunk = blob.read(min(32768, remaining))
                    if not chunk or len(chunk) > remaining:
                        raise rollup_builder.RollupSourceUnverified(truncated_error)
                    if decoder is not None:
                        decoder.decode(chunk, final=False)
                    digest.update(chunk)
                    remaining -= len(chunk)
            if decoder is not None:
                decoder.decode(b'', final=True)
    except UnicodeError:
        if encoding_error is None:
            raise
        raise rollup_builder.RollupSourceUnverified(encoding_error) from None


def _extraction_source_signature(db, project_id, *, deadline=None, shared=None):
    """Bind extraction rows without materializing large TEXT/BLOB columns."""
    shared = {} if shared is None else shared
    if "artifact_schema" not in shared:
        _verify_artifact_schema(db)
        shared["artifact_schema"] = True
    if getattr(db, 'text_factory', str) not in (str, bytes):
        raise rollup_builder.RollupSourceUnverified('rollup_text_factory_unverified')
    digest = hashlib.sha256()
    fields = ('content', 'model', 'meta')
    selected = ','.join(_inline_blob_sql(f'a.{field}') for field in fields)
    # Two-stage lookup: sort only artifact_ids on covering indexes so ORDER BY
    # never spills inline column payloads into a temporary B-tree.
    artifact_ids = [
        row[0] for row in db.execute("""
            SELECT a.artifact_id
            FROM messages m CROSS JOIN artifacts a ON a.message_id=m.message_id
            WHERE m.project_id=? AND a.kind IN
              ('extract_v1','extract_llm','canonical_projection','semantic_facts_v4')
            ORDER BY a.artifact_id
        """, (project_id,))
    ]
    for start in range(0, len(artifact_ids), 250):
        rollup_source_pages._check_deadline(deadline)
        batch = artifact_ids[start:start + 250]
        if any(type(aid) is not int for aid in batch):
            raise rollup_builder.RollupSourceUnverified('rollup_artifact_rowid_unverified')
        placeholders = ','.join('?' * len(batch))
        seen = 0
        with contextlib.closing(db.execute(
            f"SELECT a.artifact_id,a.message_id,a.project_id,a.kind,{selected},a._rowid_ "
            f"FROM artifacts a WHERE a.artifact_id IN ({placeholders}) ORDER BY a.artifact_id",
            batch,
        )) as rows:
            for row in rows:
                rollup_source_pages._check_deadline(deadline)
                if seen >= len(batch) or type(row[0]) is not int or row[0] != row[-1] or row[0] != batch[seen]:
                    raise rollup_builder.RollupSourceUnverified('rollup_artifact_rowid_unverified')
                seen += 1
                for value in row[:4]:
                    if value is None:
                        tag, encoded = b'n', b''
                    elif isinstance(value, bytes):
                        tag, encoded = b'b', value
                    elif isinstance(value, str):
                        tag, encoded = b's', value.encode('utf-8', 'surrogatepass')
                    else:
                        tag, encoded = b'v', repr(value).encode('ascii')
                    digest.update(tag)
                    digest.update(len(encoded).to_bytes(8, 'big'))
                    digest.update(encoded)
                for offset, field in enumerate(fields):
                    kind, size, value = row[4 + 3 * offset:7 + 3 * offset]
                    if isinstance(kind, bytes):
                        kind = kind.decode('ascii')
                    if kind in ('text', 'blob'):
                        if (type(size) is not int or size < 0
                                or not callable(getattr(db, 'blobopen', None))):
                            raise rollup_builder.RollupSourceUnverified('rollup_artifact_blob_unavailable')
                        tag = b'b' if kind == 'blob' or db.text_factory is bytes else b's'
                        digest.update(tag)
                        digest.update(size.to_bytes(8, 'big'))
                        _hash_sqlite_bytes(
                            db, 'artifacts', field, row[0], size, value, digest,
                            verify_utf8=(tag == b's'),
                            encoding_error='rollup_artifact_encoding_unverified',
                            truncated_error='rollup_artifact_blob_truncated',
                            unavailable_error='rollup_artifact_blob_unavailable',
                            deadline=deadline,
                        )
                    else:
                        tag, encoded = ((b'n', b'') if value is None else
                                        (b'v', repr(value).encode('ascii')))
                        digest.update(tag)
                        digest.update(len(encoded).to_bytes(8, 'big'))
                        digest.update(encoded)
        if seen != len(batch):
            raise rollup_builder.RollupSourceUnverified('rollup_artifact_rowid_unverified')
    return digest.hexdigest()


def _body_source_fingerprint(db, rowid, body_type, *, size=None, inline=None, deadline=None):
    """Hash one SQLite body in bounded byte chunks on the borrowed snapshot."""
    digest = hashlib.sha256()
    if body_type == 'null':
        digest.update(b'n')
    elif body_type == 'text':
        digest.update(b's')
        _hash_sqlite_bytes(
            db, 'messages', 'body_text', rowid, size, inline, digest,
            verify_utf8=True,
            encoding_error='rollup_body_encoding_unverified',
            truncated_error='rollup_body_blob_truncated',
            unavailable_error='rollup_blob_read_unavailable',
            deadline=deadline,
        )
    else:
        raise rollup_builder.RollupSourceUnverified('rollup_body_type_unverified')
    return digest.hexdigest()


def _verify_message_schema(db):
    """Require the message layout the signature reads; return whether HTML bodies are stored."""
    if db.execute('PRAGMA encoding').fetchone()[0].upper() != 'UTF-8':
        raise rollup_builder.RollupSourceUnverified('rollup_encoding_unverified')
    message_columns = {row[1] for row in db.execute('PRAGMA table_info(messages)')}
    revision_columns = {row[1] for row in db.execute('PRAGMA table_info(message_revisions)')}
    required = {'message_id', 'project_id', 'posted_at', 'posted_at_ts', 'content_hash', 'body_text',
                'sender_id', 'sender_name', 'sender_type', 'profession', 'organization', 'parent_id',
                'body_state', 'updated_seen'}
    if not required <= message_columns or not {'message_id', 'seq'} <= revision_columns:
        raise rollup_builder.RollupSourceUnverified('rollup_source_schema_unverified')
    if '_rowid_' in message_columns:
        raise rollup_builder.RollupSourceUnverified('rollup_rowid_unverified')
    schema = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='messages'").fetchone()
    if (schema is None or not isinstance(schema[0], str)
            or re.search(r'\bWITHOUT\s+ROWID\b', schema[0], re.IGNORECASE)):
        raise rollup_builder.RollupSourceUnverified('rollup_rowid_unverified')
    return "body_html" in message_columns


def _message_source_signature_snapshot(db, project_id, now, *, deadline=None, shared=None, dependency_signature=None):
    from registered_data import registered_data
    shared = {} if shared is None else shared
    if "html_available" not in shared:
        shared["html_available"] = _verify_message_schema(db)
    patient = db.execute("SELECT patient_name,karte_id,project_type FROM patients WHERE project_id=?",
                         (project_id,)).fetchone()
    context = db.execute("SELECT artifact_id,kind,meta FROM artifacts WHERE (project_id=? "
                         "AND kind IN ('karte_summary','project_metadata_v1','loop_candidate','loop_event')) "
                         "OR kind='semantic_policy' ORDER BY artifact_id",
                         (project_id,)).fetchall()
    rows = []
    for row in db.execute("""
      SELECT m.message_id, m.posted_at, m.posted_at_ts, m.content_hash, m._rowid_,
        m.sender_id, m.sender_name, m.sender_type, m.profession, m.organization,
        m.parent_id, m.body_state, typeof(m.body_text),
        CASE WHEN m.body_text='' THEN 1 ELSE 0 END,
        (SELECT COALESCE(MAX(r.seq),1) FROM message_revisions r WHERE r.message_id=m.message_id),
        m.updated_seen,
        octet_length(m.body_text),
        CASE WHEN typeof(m.body_text)='text' AND octet_length(m.body_text)<=32768
             THEN CAST(m.body_text AS BLOB) END
      FROM messages m WHERE m.project_id=? ORDER BY m.posted_at_ts DESC, m.message_id DESC
    """, (project_id,)):
        rollup_source_pages._check_deadline(deadline)
        rows.append((
            *row[:4],
            _body_source_fingerprint(db, row[4], row[12], size=row[16], inline=row[17], deadline=deadline),
            *row[5:16],
        ))
    # The first pass already identified every empty, fully fetched body.
    empty_ids = [r[0] for r in rows if r[11] == "full" and r[13] == 1]
    empty_sources = []
    if empty_ids:
        proofs = rollup_source_pages._empty_body_proofs(
            db, project_id, html_available=shared["html_available"], message_ids=empty_ids, deadline=deadline)
        empty_sources = [(mid, proofs.get(mid, False)) for mid in empty_ids]
    payload = (tuple(patient) if patient else None, rollup_source_pages._acquisition_state(db, project_id), [tuple(a) for a in context],
               _extraction_source_signature(db, project_id, deadline=deadline, shared=shared),
               registered_data(db, "aggregate", project_id, None),
               [tuple(r[:-1]) for r in rows],
               rollup_source_pages._attachment_count(db, project_id), empty_sources,
               rollup_builder._unrefreshed_ids([(r[0], r[-1]) for r in rows], now),
               dependency_loss.read(db, project_id)["signature"] if dependency_signature is None else dependency_signature)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def _context_work_row(table, columns, row, project_id):
    """Recognize only the context worker's progress, generation reservation and quality lease.

    Use the bounded inline values already read for the witness. Unknown, large
    or malformed rows still take the full validation and hashing path.
    """
    values = {}
    for i, field in enumerate(columns):
        kind, size, value = row[1 + 3 * i:4 + 3 * i]
        if kind in ('text', b'text'):
            if not isinstance(value, bytes) or size != len(value):
                return False
            value = value.decode('utf-8')
        elif kind in ('blob', b'blob'):
            return False
        values[field] = value
    if values.get('project_id') != project_id:
        return False
    try:
        if table == 'artifacts' and values['kind'] == context_quota.KIND:
            reservation = tuple(values[k] for k in ('artifact_id', 'content', 'created_at', 'model', 'meta', 'message_id'))
            return context_quota._readable(reservation) is not None
        times = ('created_at',) if table == 'artifacts' else ('created_at', 'updated_at', 'next_try')
        if any(type(values[k]) not in (int, float) or not math.isfinite(values[k]) or values[k] < 0 for k in times):
            return False
        if table == 'artifacts':
            return (values['message_id'] is None and values['model'] == ''
                    and strict_json(values['meta']) == {inference.VERSION_KEY: inference.CURRENT_VERSION}
                    and isinstance(strict_json(values['content']), dict))
        payload = strict_json(values['payload'])
        return (values['message_id'] == 0 and values['parent_id'] is None and values['state'] == 'pending'
                and values['next_try'] > values['updated_at'] >= values['created_at']
                and isinstance(payload, dict) and set(payload) == {'token', 'input_key'}
                and valid_hash(payload['input_key']) and isinstance(payload['token'], str)
                and re.fullmatch('[0-9a-f]{32}', payload['token']) is not None)
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def _publication_source_signature(db, project_id, *, deadline=None):
    """Bind patient rows and shared policies without retaining their source text."""
    def schema_text(value):
        return value.decode('utf-8') if isinstance(value, bytes) else value

    # Conservatively include unused patient rows: indirect progress/Loop readers
    # also depend on chunks, frozen context, attachments and withdrawal proofs.
    members = 'message_id IN (SELECT message_id FROM messages WHERE project_id=?)'
    # Only the transient publication fence ignores bookkeeping. Scans,
    # adopted versions, quality receipts and withdrawal proofs stay bound.
    work_kinds = {'artifacts': (b'patient_context_progress_v1', context_quota.KIND.encode()),
                  'fetch_jobs': (fetch_job_kinds.PATIENT_CONTEXT_SUMMARY_QUALITY_CLAIM.encode(),)}
    scopes = (('patients', 'project_id=?', (project_id,)),
              ('messages', 'project_id=?', (project_id,)),
              ('message_revisions', members, (project_id,)),
              ('attachments', members, (project_id,)),
              # Select the two scopes independently. Legacy rows may name the patient
              # only via a message. UNION keeps each row exactly once, including NULL
              # and unknown kinds, while the outer query preserves the digest order.
              ('fetch_jobs', """_rowid_ IN (
                  SELECT _rowid_ FROM fetch_jobs WHERE project_id=? AND kind IS NOT 'extract_claim'
                  UNION
                  SELECT _rowid_ FROM fetch_jobs WHERE kind IS NOT 'extract_claim'
                    AND message_id IN (SELECT message_id FROM messages WHERE project_id=?)
              )""", (project_id, project_id)),
              ('requests', 'project_id=?', (project_id,)),
              ('artifacts', """_rowid_ IN (
                  SELECT _rowid_ FROM artifacts WHERE project_id=?
                  UNION
                  SELECT _rowid_ FROM artifacts WHERE message_id IN (SELECT message_id FROM messages WHERE project_id=?)
                  UNION
                  SELECT _rowid_ FROM artifacts WHERE kind IN ('semantic_policy','med_ref_progress')
              )""", (project_id, project_id)),
              ('snapshot_meta', '1=1', ()))
    if (schema_text(db.execute('PRAGMA encoding').fetchone()[0]) != 'UTF-8'
            or getattr(db, 'text_factory', str) not in (str, bytes)):
        raise rollup_builder.RollupSourceUnverified('rollup_encoding_unverified')
    digest = hashlib.sha256()
    for table, scope, params in scopes:
        rollup_source_pages._check_deadline(deadline)
        schema = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        digest.update(table.encode('ascii') + b'\0')
        if schema is None:
            if table != 'snapshot_meta':
                raise rollup_builder.RollupSourceUnverified('rollup_publication_schema_unverified')
            digest.update(b'missing\0')
            continue
        definition = schema_text(schema[0])
        columns = [schema_text(row[1]) for row in db.execute('PRAGMA table_info(' + table + ')')]
        if (not isinstance(definition, str) or re.search(r'\bWITHOUT\s+ROWID\b', definition, re.IGNORECASE)
                or not columns or any(not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', field)
                                      or field.lower() in ('rowid', 'oid', '_rowid_') for field in columns)):
            raise rollup_builder.RollupSourceUnverified('rollup_publication_schema_unverified')
        digest.update(definition.encode('utf-8') + b'\0')
        selected = ','.join(_inline_blob_sql(f'"{field}"') for field in columns)
        ignored = work_kinds.get(table)
        kind_value = 3 + 3 * columns.index('kind') if ignored and 'kind' in columns else None
        with contextlib.closing(db.execute(
                f'SELECT _rowid_,{selected} FROM {table} WHERE {scope} ORDER BY _rowid_', params)) as rows:
            for row in rows:
                rollup_source_pages._check_deadline(deadline)
                if type(row[0]) is not int:
                    raise rollup_builder.RollupSourceUnverified('rollup_publication_rowid_unverified')
                if kind_value is not None and row[kind_value] in ignored and _context_work_row(
                        table, columns, row, project_id):
                    continue
                digest.update(b'row\0' + str(row[0]).encode('ascii') + b'\0')
                for offset, field in enumerate(columns):
                    kind, size, value = row[1 + 3 * offset:4 + 3 * offset]
                    kind = schema_text(kind)
                    digest.update(kind.encode('ascii') + b'\0')
                    if kind not in ('text', 'blob'):
                        encoded = repr(value).encode('ascii')
                        digest.update(len(encoded).to_bytes(8, 'big') + encoded)
                        continue
                    if (type(size) is not int or size < 0 or not callable(getattr(db, 'blobopen', None))):
                        raise rollup_builder.RollupSourceUnverified('rollup_publication_blob_unavailable')
                    digest.update(size.to_bytes(8, 'big'))
                    _hash_sqlite_bytes(
                        db, table, field, row[0], size, value, digest,
                        verify_utf8=(kind == 'text'),
                        encoding_error=None,
                        truncated_error='rollup_publication_blob_truncated',
                        unavailable_error='rollup_publication_blob_unavailable',
                        deadline=deadline,
                    )
        digest.update(b'end\0')
    rollup_source_pages._check_deadline(deadline)
    return digest.hexdigest()
