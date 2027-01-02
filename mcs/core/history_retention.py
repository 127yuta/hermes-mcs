#!/usr/bin/env python3
"""台帳の追記型記録（実行履歴・既読印・終了済み警告・利用受領など）を保持期間で削除する。

Split from maintenance: db_maintenance runs prune_history once a day under
the caller's run lock; every helper here works on the caller's connection.
"""
import json
import math
import re
import time

from inference_version import current_meta_pred
from ledger_cloud_usage_guard import CLOUD_USAGE_KINDS, CLOUD_USAGE_KINDS_SQL, CLOUD_USAGE_RESERVATION_SQL
from maintenance_errors import MaintenanceError

# A run that completed every stage: 'ok' with nothing recorded in error. A run that only
# deferred stages to the next pass is also 'ok' but keeps the deferrals in error and did
# not run them. Shared by the backup inventory's last_successful_run and the retention
# below that must keep the row it reads. Kept here, outside the semantic pipeline modules,
# so it never moves the candidate fingerprint.
CLEAN_OK_RUN = "status='ok' AND COALESCE(error,'')=''"

PRUNE_BATCH = 100
RETENTION_S = 90 * 86400     # runs / read_marks / finished system alerts
DRAIN_RUN_KEEP_S = 16 * 86400   # semantic_observe aggregates 14 days; keep a 2-day repair margin
ROLLUP_HISTORY_KEEP_S = 30 * 86400  # prior inference generations are comparison history, not current state
ANALYSIS_ARTIFACT_KEEP_S = ROLLUP_HISTORY_KEEP_S
# Regenerable extraction and scan artifacts: the capture path itself marks them
# invalidated when their source changes, and a newer row of the same kind, scope
# and logical unit is proof the replacement pass finished. Rows failing both tests are the
# live state of messages whose reprocessing is still queued and are never deleted.
# Scan-run kinds (patient_context_scan*) are excluded deliberately: their rows are
# the coverage evidence of what was examined and survive retention by contract.
ANALYSIS_ARTIFACT_KINDS = ("extract_llm", "extract_llm_chunk", "extract_llm_context_v1",
                           "semantic_extraction_chunk", "semantic_extraction_chunk_v2",
                           "semantic_source_manifest")
# Stored parts of a summary written in parts: kept while they can resume it,
# removed once a summary of their generation follows (_summary_part_retention_pred).
SUMMARY_PART_KIND = "semantic_summary_chunk"


def _replacement_identity_sql() -> str:
    """SQL CASE matching a newer artifact only when it replaced the same logical unit.

    Message-level extraction rows are complete replacements. Chunk rows are not:
    one regenerated chunk never proves that a different chunk of the same message
    can be discarded, so their stored chunk identity must match exactly. Missing
    identity metadata is conservative evidence against replacement, never for it.
    """
    valid = "json_valid(artifacts.meta) AND json_valid(newer.meta)"

    def same(key):
        return (f"json_extract(artifacts.meta,'$.{key}') IS NOT NULL AND "
                f"json_extract(artifacts.meta,'$.{key}')=json_extract(newer.meta,'$.{key}')")

    extract = " AND ".join((valid, same("chunk"), same("chunk_size"), same("piece_sha256"), same("context")))
    semantic = " AND ".join((valid, same("chunk_index"), same("chunk_hash"), same("start_codepoint"), same("end_codepoint")))
    return ("CASE artifacts.kind "
            f"WHEN 'extract_llm_chunk' THEN CASE WHEN {extract} THEN 1 ELSE 0 END "
            f"WHEN 'semantic_extraction_chunk' THEN CASE WHEN {semantic} THEN 1 ELSE 0 END "
            f"WHEN 'semantic_extraction_chunk_v2' THEN CASE WHEN {semantic} THEN 1 ELSE 0 END "
            "ELSE 1 END")

CLOUD_USAGE_KEEP_S = 62 * 86400
USAGE_KEEP_S = 7 * 86400        # jev_usage_today reads the JST day only
RETENTION_BATCH = 5000
# finished system alerts only: every other outbox kind doubles as dedupe
# or history evidence (semantic_notice delivery keys, signal cooldowns,
# urgent daily caps, digest supersession, attachment followups)
RETAINED_ALERT_KINDS = ("session_expired", "session_recovered", "run_failed",
                        "health_write_failed", "health_watch_stalled")

def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'

# ---------- M3 + retention: daily database upkeep ----------

def _tables(con) -> set:
    return {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _delete_batched(con, table: str, where: str, params=()) -> int:
    """Delete matching rows in short write transactions."""
    total = 0
    while True:
        with con:
            n = con.execute(
                f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM "
                f"{table} WHERE {where} LIMIT {RETENTION_BATCH})",
                params).rowcount
        total += n
        if n < RETENTION_BATCH:
            return total


def _prune_semantic_usage(con, cutoff):
    """Keep unresolved summary requests and receipts with missing evidence."""
    from semantic_runtime import patient_summary_usage_prunable

    total, last_id = 0, 0
    while True:
        with con:
            if not con.in_transaction:
                con.execute("BEGIN IMMEDIATE")
            rows = con.execute("SELECT artifact_id,project_id,meta FROM artifacts "
                               "WHERE kind='semantic_usage' AND created_at<? AND artifact_id>? "
                               "ORDER BY artifact_id LIMIT ?", (cutoff, last_id, RETENTION_BATCH)).fetchall()
            removable = []
            for artifact_id, pid, raw in rows:
                if not patient_summary_usage_prunable(con, pid, raw):
                    continue
                removable.append(artifact_id)
            for artifact_id in removable:
                total += con.execute("DELETE FROM artifacts WHERE artifact_id=? AND kind='semantic_usage'",
                                     (artifact_id,)).rowcount
        if len(rows) < RETENTION_BATCH:
            return total
        last_id = rows[-1][0]


def _scan_snapshot_held_ids(con, rows):
    """Artifact ids in this deletion batch still referenced by an unfinished scan snapshot."""
    import patient_context_scan_snapshot

    groups = {}
    held = set()
    for artifact_id, kind, pid, mid in rows:
        if kind != "extract_llm":
            continue
        if type(pid) is not int or pid <= 0:
            row = (con.execute("SELECT project_id FROM messages WHERE message_id=?", (mid,)).fetchone()
                   if type(mid) is int else None)
            pid = row[0] if row is not None else None
        if type(pid) is not int or pid <= 0 or type(mid) is not int or mid <= 0:
            held.add(artifact_id)
            continue
        groups.setdefault((pid, mid), []).append(artifact_id)
    for (pid, mid), artifact_ids in groups.items():
        refs = patient_context_scan_snapshot.active_summary_artifact_ids(con, pid, mid)
        if refs is None:
            held.update(artifact_ids)
        else:
            held.update(set(artifact_ids) & refs)
    return held


def _summary_generation_sql(meta: str) -> str:
    """The summary meaning generation of a stored row (semantic_summary_chunks.row_generation):
    a positive integer under ``summary_meaning_generation``, otherwise generation 1."""
    value = f"json_extract({meta},'$.summary_meaning_generation')"
    return (f"CASE WHEN json_valid({meta}) AND json_type({meta},'$.summary_meaning_generation')='integer' "
            f"AND {value}>=1 THEN {value} ELSE 1 END")


def _summary_part_retention_pred():
    """Stored summary parts (semantic_summary_chunk) whose summary was written.

    A part exists only so a summary interrupted by its deadline resumes without
    asking the model again; while no summary of its generation (or a later one)
    follows it for the same post, it is that resume state and is kept, however
    old. A later summary row for the post is the proof that the pass finished
    (or the post moved on), the same replacement rule as the chunks above."""
    return ("kind=? AND created_at < ? AND EXISTS(SELECT 1 FROM artifacts summary "
            "WHERE summary.kind='semantic_summary' "
            "AND summary.project_id IS artifacts.project_id "
            "AND summary.message_id IS artifacts.message_id "
            "AND summary.artifact_id > artifacts.artifact_id AND "
            + _summary_generation_sql("summary.meta") + " >= " + _summary_generation_sql("artifacts.meta") + ")")


def _analysis_retention_pred():
    invalidated = ("CASE WHEN json_valid(meta) THEN "
                   "json_extract(meta,'$.invalidated') IS 1 ELSE 0 END")
    superseded = ("EXISTS(SELECT 1 FROM artifacts newer WHERE newer.kind=artifacts.kind "
                  "AND newer.project_id IS artifacts.project_id "
                  "AND newer.message_id IS artifacts.message_id "
                  "AND newer.artifact_id > artifacts.artifact_id AND "
                  + _replacement_identity_sql() + ")")
    return ("((kind IN (" + ",".join("?" for _ in ANALYSIS_ARTIFACT_KINDS) + ") AND created_at < ? AND ("
            + invalidated + " OR NOT " + current_meta_pred("meta") + ") AND " + superseded + ") OR ("
            + _summary_part_retention_pred() + "))")


def _prune_analysis_artifacts(con, cutoff):
    """Delete dead, replaced analysis artifacts (and summary parts whose summary was
    written) except inputs an unfinished scan can still restore."""
    total, last_id = 0, 0
    pred = _analysis_retention_pred()
    while True:
        with con:
            if not con.in_transaction:
                con.execute("BEGIN IMMEDIATE")
            rows = con.execute(
                "SELECT artifact_id,kind,project_id,message_id FROM artifacts WHERE " + pred
                + " AND artifact_id>? ORDER BY artifact_id LIMIT ?",
                (*ANALYSIS_ARTIFACT_KINDS, cutoff, SUMMARY_PART_KIND, cutoff,
                 last_id, RETENTION_BATCH)).fetchall()
            held = _scan_snapshot_held_ids(con, rows)
            for artifact_id, _kind, _pid, _mid in rows:
                if artifact_id in held:
                    continue
                total += con.execute("DELETE FROM artifacts WHERE artifact_id=?", (artifact_id,)).rowcount
        if len(rows) < RETENTION_BATCH:
            return total
        last_id = rows[-1][0]


def _json_object(raw, limit=None):
    """``raw`` parsed as a JSON object, or None when it is not one.

    ``limit`` (characters) also rejects a non-string or longer value unparsed."""
    from mcs_util import strict_json
    if limit is not None and (not isinstance(raw, str) or len(raw) > limit):
        return None
    try:
        value = strict_json(raw)
    except (TypeError, ValueError, RecursionError, OverflowError):
        return None
    return value if isinstance(value, dict) else None


_USAGE_COLUMNS = ("artifact_id,kind,project_id,"
                  "CASE WHEN typeof(meta)='text' AND length(meta)<=32768 THEN meta END")


def _receipt_batch(con, rows, cutoff):
    """Age a reservation and its result together, even across a commit boundary.

    An in-window result still needs its original reservation for accounting and
    resend checks. An ordinary expired pair is inspected by all three owners in
    the same transaction. Disposition-only records retain their own lifetime.
    """
    batch = [(row, _json_object(row[3], limit=32768)) for row in rows if row[1] in CLOUD_USAGE_KINDS]
    keys = {meta['reservation_id'] for _, meta in batch
            if meta is not None and isinstance(meta.get('reservation_id'), str)}
    if not keys:
        return batch, set(), []
    remaining, pairs = set(), []
    # The predicate of the partial reservation index is needed for a keyed
    # lookup. Aggregate first so duplicate receipts cannot expand the batch.
    # Count proven expirations: MAX(created_at) would silently skip a missing timestamp.
    for key, expired, count, reserve, result in con.execute(
            f"SELECT {CLOUD_USAGE_RESERVATION_SQL},"
            "COUNT(*) FILTER (WHERE typeof(created_at) IN ('integer','real') AND created_at<?),COUNT(*),"
            "MAX(artifact_id) FILTER (WHERE kind='cloud_usage_reserve'),"
            "MAX(artifact_id) FILTER (WHERE kind='cloud_usage_result') "
            f"FROM artifacts WHERE kind IN {CLOUD_USAGE_KINDS_SQL} "
            "AND kind IN ('cloud_usage_reserve','cloud_usage_result') "
            f"AND {CLOUD_USAGE_RESERVATION_SQL} IN (SELECT value FROM json_each(?)) GROUP BY 1",
            (cutoff, json.dumps(sorted(keys)))):
        if expired != count:
            remaining.add(key)
        elif count == 2 and reserve is not None and result is not None:
            pairs.append((reserve, result))
    pinned = {row[0] for row, meta in batch if meta is not None and
              isinstance(meta.get('reservation_id'), str) and meta['reservation_id'] in remaining}
    peers = {aid for pair in pairs for aid in pair}.difference(row[0] for row in rows)
    if peers:
        for row in con.execute(f"SELECT {_USAGE_COLUMNS} FROM artifacts "
                               "WHERE artifact_id IN (SELECT value FROM json_each(?)) AND created_at<?",
                               (json.dumps(sorted(peers)), cutoff)):
            rows.append(row)
            batch.append((row, _json_object(row[3], limit=32768)))
    return batch, pinned, pairs


def _source_repair_cloud_pins(con, old):
    """Pin only this deletion batch's source-repair receipts and ambiguous patient scopes.

    A local repair's rows (``repair_backend``) cite no receipt, so they neither pin nor hold one."""
    from mcs_util import valid_hash
    import patient_context_artifacts

    header_kind = 'patient_context_source_quality_repair_v1'
    slot_kind = 'patient_context_source_quality_repair_candidate_v1'

    def uuid_ok(value):
        return isinstance(value, str) and re.fullmatch('[0-9a-f]{32}', value) is not None

    if con.execute('SELECT 1 FROM artifacts WHERE kind IN (?,?) AND '
                   "(typeof(project_id)!='integer' OR project_id<=0) LIMIT 1", (header_kind, slot_kind)).fetchone():
        raise MaintenanceError('source_repair_retention_scope_invalid')
    has_repair = con.execute("SELECT 1 FROM artifacts WHERE kind IN (?,?) AND (CASE WHEN json_valid(meta) "
                             "THEN json_extract(meta,'$.repair_backend') END IS NOT ?) LIMIT 1",
                             (header_kind, slot_kind, patient_context_artifacts.LOCAL_REPAIR)).fetchone() is not None
    unattributed_ids = {row[0] for row, meta in old if meta is None} if has_repair else set()
    if (any(not (type(row[2]) is int and row[2] > 0)
            and not (meta is not None and type(meta.get('project_id')) is int and meta['project_id'] > 0)
            for row, meta in old)
            and has_repair):
        raise MaintenanceError('source_repair_retention_scope_invalid')
    projects = {pid for row, meta in old for pid in (row[2], meta.get('project_id') if meta else None)
                if type(pid) is int and pid > 0}
    wanted_ids = {row[0] for row, _ in old if row[1] == 'cloud_usage_reserve'}
    batch_uuids = {meta['reservation_id'] for _, meta in old if meta is not None and uuid_ok(meta.get('reservation_id'))}
    referenced_uuids = set()
    if batch_uuids:
        # Adoption treats a UUID as global.  Keep conflicting scopes/results
        # as rejection evidence instead of deleting them back into a PASS.
        for (reservation_id,) in con.execute(
                "SELECT DISTINCT r.value FROM artifacts a, "
                "json_each(CASE WHEN json_valid(a.meta) THEN a.meta ELSE '{}' END) r "
                "WHERE a.kind=? AND r.key='reservation_id' AND r.type='text' "
                "AND r.value IN (SELECT value FROM json_each(?))", (slot_kind, json.dumps(sorted(batch_uuids)))):
            referenced_uuids.add(reservation_id)
    unattributed_ids.update(row[0] for row, meta in old
                            if meta is not None and uuid_ok(meta.get('reservation_id'))
                            and meta['reservation_id'] in referenced_uuids)
    if wanted_ids:
        for _, low, high in con.execute(
                "SELECT json_extract(meta,'$.reservation_artifact_id'),MIN(project_id),MAX(project_id) "
                'FROM artifacts WHERE kind=? AND CASE WHEN json_valid(meta) THEN '
                "json_extract(meta,'$.reservation_artifact_id') IN (SELECT value FROM json_each(?)) END "
                "GROUP BY json_extract(meta,'$.reservation_artifact_id')", (slot_kind, json.dumps(sorted(wanted_ids)))):
            if low != high:
                raise MaintenanceError('source_repair_retention_scope_invalid')
            projects.add(low)
    if not projects:
        return set(), unattributed_ids
    wanted_uuids = {(pid, meta['reservation_id']) for row, meta in old
                    if meta is not None and uuid_ok(meta.get('reservation_id'))
                    for pid in (row[2], meta.get('project_id')) if type(pid) is int and pid > 0}
    held, reserve_ids, reservations = set(), unattributed_ids, {}
    source_projects = set()
    query = ("SELECT a.kind,a.project_id,CASE WHEN typeof(a.meta)='text' AND length(a.meta)<=32768 THEN a.meta END "
             'FROM json_each(?) p CROSS JOIN artifacts a WHERE a.project_id=p.value AND a.kind IN (?,?)')
    for kind, pid, raw in con.execute(query, (json.dumps(sorted(projects)), header_kind, slot_kind)):
        meta = _json_object(raw, limit=32768)
        try:
            if patient_context_artifacts.repair_backend(meta) == patient_context_artifacts.LOCAL_REPAIR:
                continue
        except ValueError:
            meta = None   # a damaged mark holds the patient's receipts below
        source_projects.add(pid)
        if (meta is None or not valid_hash(meta.get('repair_input_key'))
                or 'project_id' in meta and (type(meta['project_id']) is not int or meta['project_id'] != pid)):
            held.add(pid)
            continue
        if kind == header_kind:
            if not con.execute('SELECT 1 FROM artifacts WHERE kind=? AND project_id=? AND CASE WHEN json_valid(meta) THEN '
                               "json_extract(meta,'$.repair_input_key')=? END LIMIT 1",
                               (slot_kind, pid, meta['repair_input_key'])).fetchone():
                held.add(pid)
            continue
        import original_source_keys
        source_key, artifact_id = meta.get('source_key'), meta.get('reservation_artifact_id')
        if (not ((type(source_key) is int and source_key > 0)
                 or original_source_keys.valid(source_key))
                or not valid_hash(meta.get('unit_key')) or type(artifact_id) is not int
                or not 0 < artifact_id < 2**63 or not uuid_ok(meta.get('reservation_id'))
                or not valid_hash(meta.get('request_fp'))):
            held.add(pid)
            continue
        reservation = (pid, meta['reservation_id'])
        if artifact_id not in wanted_ids and reservation not in wanted_uuids:
            continue
        if artifact_id in wanted_ids:
            reserve_ids.add(artifact_id)
        if reservation in wanted_uuids:
            if reservation in reservations and reservations[reservation] != meta['request_fp']:
                held.add(pid)
            reservations[reservation] = meta['request_fp']
        original = con.execute("SELECT kind,project_id,CASE WHEN typeof(meta)='text' AND length(meta)<=32768 "
                               'THEN meta END FROM artifacts WHERE artifact_id=?', (artifact_id,)).fetchone()
        if original is not None:
            saved = _json_object(original[2], limit=32768)
            if (original[0] != 'cloud_usage_reserve' or original[1] != pid or saved is None
                    or any(saved.get(field) != meta[field] for field in ('reservation_id', 'request_fp', 'unit_key'))
                    or type(saved.get('project_id')) is not int or saved['project_id'] != pid):
                held.add(pid)
                continue
    for row, meta in old:
        row_scope = (row[2], meta.get('project_id') if meta else None)
        pid = next((scope for scope in row_scope if scope in source_projects), row[2])
        if pid not in source_projects:
            continue
        if meta is None or type(meta.get('project_id')) is not int or meta['project_id'] != row[2]:
            # Both scope assertions matter; retain this bounded batch row even if only its metadata identifies the patient.
            reserve_ids.add(row[0])
            held.add(pid)
        elif not uuid_ok(meta.get('reservation_id')) or not valid_hash(meta.get('request_fp')):
            held.add(pid)
        elif ((pid, meta['reservation_id']) in reservations
              and meta['request_fp'] != reservations[(pid, meta['reservation_id'])]):
            held.add(pid)
        elif row[1] in ('cloud_usage_result', 'cloud_usage_disposition') and (pid, meta['reservation_id']) in reservations:
            reserve_ids.add(row[0])
    return held, reserve_ids


def _attachment_cloud_pins(con, batch):
    """Keep adopted OCR receipts and unfinished OCR owners without granting adoption."""
    uuids = {meta['reservation_id'] for _, meta in batch if meta is not None
             and isinstance(meta.get('reservation_id'), str)}
    held, references, protected = set(), set(), set()
    has_ocr = con.execute("SELECT 1 FROM artifacts WHERE kind='attachment_extract_v1' OR "
        "kind='cloud_usage_reserve' AND CASE WHEN json_valid(meta) THEN "
        "json_extract(meta,'$.owner.source_type')='attachment_ocr' END LIMIT 1").fetchone() is not None
    for pid, raw in con.execute("SELECT project_id,CASE WHEN typeof(content)='text' AND length(content)<=4194304 "
            "THEN content END FROM artifacts WHERE kind='attachment_extract_v1'"):
        if type(pid) is not int or pid <= 0:
            raise MaintenanceError('attachment_inference_retention_scope_invalid')
        doc = _json_object(raw)
        if doc is None:
            held.add(pid)
            continue
        if doc.get('stage') == 'local':
            continue
        ids = doc.get('reservation_artifact_ids')
        if (doc.get('stage') != 'cloud' or not isinstance(ids, list) or not 0 < len(ids) <= 512
                or any(type(item) is not int or not 0 < item < 2**63 for item in ids)):
            held.add(pid)
            continue
        references.update(ids)
    # Follow global UUID identity too: deleting a conflicting scope must not erase rejection evidence.
    for artifact_id, raw in con.execute("SELECT artifact_id,CASE WHEN typeof(meta)='text' AND length(meta)<=32768 "
            "THEN meta END FROM artifacts WHERE kind='cloud_usage_reserve' AND ("
            "artifact_id IN (SELECT value FROM json_each(?)) OR CASE WHEN json_valid(meta) THEN "
            "json_extract(meta,'$.reservation_id') IN (SELECT value FROM json_each(?)) END)",
            (json.dumps(sorted(references)), json.dumps(sorted(uuids)))):
        meta = _json_object(raw)
        owner = meta.get('owner') if meta else None
        if artifact_id in references or isinstance(owner, dict) and owner.get('source_type') == 'attachment_ocr':
            references.add(artifact_id)
            if meta is not None and isinstance(meta.get('reservation_id'), str):
                protected.add(meta['reservation_id'])
    pinned = set()
    for row, meta in batch:
        owner = meta.get('owner') if meta else None
        if (row[0] in references or meta is None and has_ocr
                or meta is not None and (isinstance(meta.get('reservation_id'), str) and meta['reservation_id'] in protected
                    or isinstance(owner, dict) and owner.get('source_type') == 'attachment_ocr')):
            pinned.add(row[0])
    return held, pinned


def _context_scan_cloud_pins(con, batch):
    """Keep receipts that current patient-context scans, summaries and summary repairs still cite."""
    from inference_version import is_current, read_version

    def scope(value):
        return type(value) is int and value > 0

    def row_id(value):
        return type(value) is int and 0 < value < 2**63

    summary_kind = 'patient_context_v1'
    repair_kind = 'patient_context_summary_quality_repair_v1'
    candidate_kind = 'patient_context_summary_quality_repair_candidate_v1'
    citing_kinds = ('patient_context_scan_chunk_v1', 'patient_context_scan_v1',
                    'patient_context_scan_rescan_chunk_v1', 'patient_context_scan_rescan_v1',
                    summary_kind, repair_kind, candidate_kind)
    if not batch:
        return set(), set()
    uuids = {meta['reservation_id'] for _, meta in batch if meta is not None
             and isinstance(meta.get('reservation_id'), str)}
    projects = {pid for row, meta in batch for pid in (row[2], meta.get('project_id') if meta else None) if scope(pid)}
    # A reservation UUID is global evidence: its owning patient's citations decide
    # every row carrying it, so a conflicting scope is not deleted back into a PASS.
    reserves = {}
    if uuids:
        for artifact_id, pid, reservation_id in con.execute(
                f"SELECT artifact_id,project_id,{CLOUD_USAGE_RESERVATION_SQL} FROM artifacts "
                f"WHERE kind IN {CLOUD_USAGE_KINDS_SQL} AND kind='cloud_usage_reserve' "
                f"AND {CLOUD_USAGE_RESERVATION_SQL} IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted(uuids)),)):
            reserves[artifact_id] = reservation_id
            if scope(pid):
                projects.add(pid)
    held, citing, references, protected = set(), set(), set(), set()
    candidates, repaired, repair_refs = {}, set(), []
    # The currentness test runs here, not in SQL: current_meta_pred() silently
    # drops an unreadable row, which must hold its patient instead.
    query = ("SELECT a.artifact_id,a.kind,a.project_id,CASE WHEN typeof(a.meta)='text' AND length(a.meta)<=4194304 "
             'THEN a.meta END FROM json_each(?) p CROSS JOIN artifacts a WHERE a.project_id=p.value AND a.kind IN ('
             + ','.join('?' for _ in citing_kinds) + ')')
    for artifact_id, kind, pid, raw in con.execute(query, (json.dumps(sorted(projects)), *citing_kinds)):
        meta = _json_object(raw)
        if meta is None or read_version(meta) is None:
            held.add(pid)
            continue
        if kind == candidate_kind:
            candidates[artifact_id] = (pid, meta.get('input_key'))
            continue
        if not is_current(meta):
            continue
        if kind == repair_kind:
            # The spent repair names its reservation directly; candidate content is never read here.
            if not row_id(meta.get('reservation_artifact_id')) or not isinstance(meta.get('reservation_id'), str):
                held.add(pid)
                continue
            references.add(meta['reservation_artifact_id'])
            protected.add(meta['reservation_id'])
            repaired.add((pid, meta.get('input_key')))
            citing.add(pid)
            continue
        if 'cloud_receipts' in meta:
            receipts = meta['cloud_receipts']
            if (type(receipts) is not list or not 1 <= len(receipts) <= 128
                    or any(type(ref) is not dict or not row_id(ref.get('artifact_id')) for ref in receipts)):
                held.add(pid)
                continue
            references.update(ref['artifact_id'] for ref in receipts)
            citing.add(pid)
        if kind == summary_kind and meta.get('quality_repair_ref') is not None:
            ref = meta['quality_repair_ref']
            if type(ref) is not dict or not row_id(ref.get('artifact_id')):
                held.add(pid)
            else:
                repair_refs.append((pid, ref['artifact_id']))
    for pid, artifact_id in repair_refs:
        owner, input_key = candidates.get(artifact_id, (None, None))
        if owner != pid or (pid, input_key) not in repaired:
            held.add(pid)   # a published repair whose reservation cannot be traced
    protected.update(reservation_id for artifact_id, reservation_id in reserves.items() if artifact_id in references)
    pinned = {row[0] for row, meta in batch
              if row[0] in references or meta is None and row[2] in citing
              or meta is not None and isinstance(meta.get('reservation_id'), str) and meta['reservation_id'] in protected}
    return held, pinned


def _mark_cloud_usage_pruned(con, cutoff):
    """Durably record how far usage was pruned, in the deleting transaction: a period
    budget starting before it cannot be counted even if the clock later moves back."""
    rows = con.execute("SELECT artifact_id,content FROM artifacts WHERE kind='cloud_usage_pruned_before' "
                       "ORDER BY artifact_id").fetchall()
    if not rows:
        con.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('cloud_usage_pruned_before',?,?)",
                    (repr(float(cutoff)), time.time()))
        return
    try:
        marks = [float(content) for _, content in rows]
    except (TypeError, ValueError):
        return   # an unreadable mark keeps period budgets stopped; its lost range is never overwritten
    if len(rows) != 1 or not math.isfinite(marks[0]):
        return   # likewise for duplicates or a non-finite mark
    if marks[0] < cutoff:
        con.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (repr(float(cutoff)), rows[0][0]))


def _prune_local_replacement_records(con, pid, raw):
    """Delete the ``superseded_local`` records of one reservation that was just pruned.

    Local work may replace a paid request long after it was sent, so the record of that is
    younger than its reservation. It says nothing without the reservation and would otherwise
    stay behind as a disposition no reservation explains."""
    from mcs_util import strict_json
    try:
        reservation_id = strict_json(raw).get('reservation_id')
    except (TypeError, ValueError, RecursionError, OverflowError, AttributeError):
        return 0
    if not isinstance(reservation_id, str):
        return 0
    return con.execute(
        f"DELETE FROM artifacts WHERE kind IN {CLOUD_USAGE_KINDS_SQL} AND kind='cloud_usage_disposition' "
        f"AND {CLOUD_USAGE_RESERVATION_SQL}=? AND project_id IS ? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.disposition') END='superseded_local'",
        (reservation_id, pid)).rowcount


def _prune_cloud_usage(con, cutoff):
    """Delete expired cloud accounting, keeping evidence that repairs, attachment OCR and patient context still cite."""
    total, last_id = 0, 0
    kinds = (*CLOUD_USAGE_KINDS, 'cloud_usage_dryrun', 'cloud_compare_v1')
    # Spending a patient-context reset carried over ages out with the rows it replaced.
    from cloud_usage_accounting import expired_carryover_ids
    with con:
        if not con.in_transaction:
            con.execute('BEGIN IMMEDIATE')
        expired = expired_carryover_ids(con, cutoff)
        if expired:
            _mark_cloud_usage_pruned(con, cutoff)
        for artifact_id in expired:
            total += con.execute('DELETE FROM artifacts WHERE artifact_id=?', (artifact_id,)).rowcount
    while True:
        with con:
            if not con.in_transaction:
                con.execute('BEGIN IMMEDIATE')
            rows = con.execute(f"SELECT {_USAGE_COLUMNS} FROM artifacts WHERE kind IN (" + ','.join('?' for _ in kinds)
                + ') AND created_at<? AND artifact_id>? ORDER BY artifact_id LIMIT ?',
                (*kinds, cutoff, last_id, RETENTION_BATCH)).fetchall()
            if not rows:
                return total
            # Advance only over the original page, not over a later result added to it.
            last_id, finished = rows[-1][0], len(rows) < RETENTION_BATCH
            batch, pinned_ids, pairs = _receipt_batch(con, rows, cutoff)
            held, repair_ids = _source_repair_cloud_pins(con, batch)
            attachment_held, attachment_ids = _attachment_cloud_pins(con, batch)
            context_held, context_ids = _context_scan_cloud_pins(con, batch)
            held.update(attachment_held, context_held)
            pinned_ids.update(repair_ids, attachment_ids, context_ids)
            pinned_ids.update(row[0] for row, _ in batch if row[2] in held)
            for pair in pairs:
                if not pinned_ids.isdisjoint(pair):
                    pinned_ids.update(pair)
            _mark_cloud_usage_pruned(con, cutoff)
            for artifact_id, kind, pid, raw in rows:
                if artifact_id in pinned_ids:
                    continue
                deleted = con.execute('DELETE FROM artifacts WHERE artifact_id=? AND kind=?', (artifact_id, kind)).rowcount
                total += deleted
                if deleted and kind == 'cloud_usage_reserve':
                    total += _prune_local_replacement_records(con, pid, raw)
        if finished:
            return total


def _outbox_refs(con, tables: set) -> str:
    """NOT EXISTS guards for every column that can name an outbox event.

    Any table column named event_id or ending in '_event_id' (intent
    batches/cards, task reminders, renders.intent_event_id, tables added
    later) and the restore-hold events_json lists pin their rows."""
    guards = []
    for table in sorted(tables - {"notify_outbox"}):
        if table.startswith(("sqlite_", "messages_fts")):
            continue
        for col in [r[1] for r in con.execute(
                f"PRAGMA table_info({_quote(table)})")]:
            if col == "event_id" or col.endswith("_event_id"):
                guards.append(
                    f"NOT EXISTS(SELECT 1 FROM {_quote(table)} r "
                    f"WHERE r.{_quote(col)}=notify_outbox.event_id)")
    if "notification_restore_holds" in tables:
        guards.append(
            "NOT EXISTS(SELECT 1 FROM notification_restore_holds h, "
            "json_each(CASE WHEN json_valid(h.events_json) THEN h.events_json "
            "ELSE '[]' END) e WHERE e.value=notify_outbox.event_id)")
    return " AND ".join(guards) or "1"


def _prune_unsent_renders(con, cutoff: float, tables: set) -> int:
    """Delete superseded never-delivered renders with their parts and
    attempts, in short batches. Only renders with no external effect
    qualify: state not_sent/cancelled, every part and attempt not_sent,
    spec file already gone (spec_published=0), a later render on the
    card (or a card-less notice), and no intent binding or restore hold
    naming the render or its attempts."""
    need = {"notification_renders", "notification_render_parts",
            "notification_delivery_attempts", "notification_intent_cards",
            "notification_restore_holds"}
    if not need <= tables:
        return 0
    total = 0
    while True:
        ids = [r[0] for r in con.execute(
            """SELECT r.delivery_id FROM notification_renders r
               WHERE r.state IN ('not_sent','cancelled') AND r.updated_at < ?
                 AND r.spec_published=0
                 AND (r.card_id IS NULL OR EXISTS(
                   SELECT 1 FROM notification_renders s
                   WHERE s.card_id=r.card_id AND s.render_rev>r.render_rev))
                 AND NOT EXISTS(SELECT 1 FROM notification_render_parts p
                   WHERE p.delivery_id=r.delivery_id AND p.state!='not_sent')
                 AND NOT EXISTS(SELECT 1 FROM notification_delivery_attempts a
                   WHERE a.delivery_id=r.delivery_id AND a.state!='not_sent')
                 AND r.delivery_id NOT IN (SELECT delivery_id
                   FROM notification_intent_cards WHERE delivery_id IS NOT NULL)
                 AND r.delivery_id NOT IN (SELECT delivery_id
                   FROM notification_restore_holds WHERE delivery_id IS NOT NULL)
                 AND NOT EXISTS(SELECT 1 FROM notification_delivery_attempts a
                   JOIN notification_restore_holds h ON h.attempt_id=a.attempt_id
                   WHERE a.delivery_id=r.delivery_id)
               LIMIT ?""", (cutoff, PRUNE_BATCH))]
        if not ids:
            return total
        marks = ",".join("?" * len(ids))
        with con:
            for table in ("notification_render_parts",
                          "notification_delivery_attempts",
                          "notification_renders"):
                con.execute(f"DELETE FROM {table} WHERE delivery_id IN ({marks})", ids)
        total += len(ids)
        if len(ids) < PRUNE_BATCH:
            return total


def prune_history(con, now: float | None = None) -> dict:
    """Age-based retention for append-only bookkeeping.

    - runs older than RETENTION_S, keeping the newest row of every status
      (backup/signal freshness read MAX(finished_at) per status), the newest
      clean 'ok' run (CLEAN_OK_RUN, the backup's last successful
      run) and any 'running' row;
    - read_marks older than RETENTION_S (was_marked only asks about the
      current snapshot timestamp);
    - finished system alerts (RETAINED_ALERT_KINDS, accepted/suppressed)
      older than RETENTION_S that no table or restore hold references;
    - semantic_drain_run metrics older than DRAIN_RUN_KEEP_S and Jev usage
      receipts older than USAGE_KEEP_S, retaining unresolved summary requests;
    - never-delivered renders older than RETENTION_S with their parts and
      attempts (_prune_unsent_renders), then view manifests older than
      RETENTION_S that are not their card's newest and that no render,
      acknowledgement or action token references.
    Kept on purpose: delivered renders and their parts/attempts (proof of
    what was shown, read by stats and reconcile), command_receipts
    (approval, stamp, dictionary and update provenance and command
    idempotency), notification_acknowledgements, round_confirmations and
    daily_closings (human action records), thread_read_marks and message_reaction_actor_fetch (one current-state
    row per thread/message, not a log), message_revisions (the edit audit trail), done/failed
    fetch_jobs (dedupe and state markers: reply reconciliation, the
    semantic scheduler row, QC gating), every other outbox kind and every
    other artifact kind (fingerprint caches, evaluation id references), except
    prior-generation patient_rollup rows beyond the newest fallback kept
    for each patient."""
    now = time.time() if now is None else now
    cutoff = now - RETENTION_S
    tables = _tables(con)
    out = {}
    if "runs" in tables:
        # the backup inventory's last_successful_run is the newest clean 'ok' run, which
        # a newer 'ok' run with only deferrals would otherwise leave unprotected
        out["runs"] = _delete_batched(
            con, "runs", "started_at < ? AND status IS NOT 'running' "
            "AND run_id NOT IN (SELECT MAX(run_id) FROM runs GROUP BY status) "
            f"AND run_id NOT IN (SELECT run_id FROM runs WHERE {CLEAN_OK_RUN} AND finished_at="
            f"(SELECT MAX(finished_at) FROM runs WHERE {CLEAN_OK_RUN}))",
            (cutoff,))
    if "read_marks" in tables:
        out["read_marks"] = _delete_batched(
            con, "read_marks", "marked_at < ?", (cutoff,))
    if "notify_outbox" in tables:
        kinds = ",".join("?" * len(RETAINED_ALERT_KINDS))
        out["alerts"] = _delete_batched(
            con, "notify_outbox",
            f"kind IN ({kinds}) AND state IN ('accepted','suppressed') "
            "AND created_at < ? AND COALESCE(updated_at, created_at) < ? "
            f"AND {_outbox_refs(con, tables)}",
            (*RETAINED_ALERT_KINDS, cutoff, cutoff))
    out["unsent_renders"] = _prune_unsent_renders(con, cutoff, tables)
    if {"notification_view_manifests", "notification_renders",
            "notification_acknowledgements",
            "notification_action_tokens"} <= tables:
        out["view_manifests"] = _delete_batched(
            con, "notification_view_manifests",
            "created_at < ? AND manifest_id < (SELECT MAX(m.manifest_id) "
            "FROM notification_view_manifests m "
            "WHERE m.card_id=notification_view_manifests.card_id) "
            "AND manifest_id NOT IN (SELECT manifest_id FROM notification_renders "
            "WHERE manifest_id IS NOT NULL) "
            "AND manifest_id NOT IN (SELECT manifest_id "
            "FROM notification_acknowledgements) "
            "AND manifest_id NOT IN (SELECT need_manifest_id "
            "FROM notification_action_tokens WHERE need_manifest_id IS NOT NULL)",
            (cutoff,))
    if "artifacts" in tables:
        out["drain_runs"] = _delete_batched(
            con, "artifacts", "kind='semantic_drain_run' AND created_at < ?",
            (now - DRAIN_RUN_KEEP_S,))
        out["usage_receipts"] = _prune_semantic_usage(con, now - USAGE_KEEP_S)
        out["cloud_usage_receipts"] = _prune_cloud_usage(con, now - CLOUD_USAGE_KEEP_S)
        out["patient_rollups"] = _delete_batched(
            con, "artifacts", "kind='patient_rollup' AND created_at < ? AND artifacts.project_id IS NOT NULL AND NOT "
            + current_meta_pred("meta")
            + " AND artifacts.artifact_id < (SELECT MAX(prev.artifact_id) FROM artifacts prev "
            "WHERE prev.kind='patient_rollup' AND prev.project_id=artifacts.project_id AND NOT "
            + current_meta_pred("prev.meta") + ")",
            (now - ROLLUP_HISTORY_KEEP_S,))
        # dead when the capture path invalidated it or its inference generation
        # rotated, and proven replaced once a newer row of the same kind, scope
        # and logical unit exists — both conditions together, so a message whose
        # reprocessing is still queued keeps its only extraction state
        out["analysis_artifacts"] = _prune_analysis_artifacts(con, now - ANALYSIS_ARTIFACT_KEEP_S)
    return out
