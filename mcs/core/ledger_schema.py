"""Own ledger schema initialization on a borrowed connection.

The initializer owns its DDL/backfill transactions. The Ledger constructor owns
connection creation, connection settings and close; read audits own no transaction.
The caller supplies the supported version, whose static literal remains in ledger.
Versioned migrations live in ledger_migrations, relation guards in
ledger_relation_guards, cloud usage guards in ledger_cloud_usage_guard and the
static recovery contract in ledger_static_contract.
"""

import sqlite3
from contextlib import contextmanager
from functools import partial

import ledger_migrations
from ledger_migrations import MigrationError
from ledger_static_contract import KEY_FENCES, _key_fence_breached

# Kept re-exports: cloud_usage_accounting, cloud_usage_tally, update_execution
# and patient_context_reset still import these names through ledger_schema, and
# the two cloud usage modules feed extraction fingerprints, so their imports
# cannot move without restaling results.
from ledger_cloud_usage_guard import (  # noqa: F401
    _CLOUD_USAGE_DDL, CLOUD_USAGE_GUARD_DDL, CLOUD_USAGE_INDEX, CLOUD_USAGE_KINDS,
    CLOUD_USAGE_KINDS_SQL, CLOUD_USAGE_ORDER_INDEX, CLOUD_USAGE_RESERVATION_SQL,
    CLOUD_USAGE_UNIT_INDEX, CLOUD_USAGE_UNIT_KEY_SQL, cloud_usage_guard_state,
    cloud_usage_order_index_state, cloud_usage_unit_index_state, install_cloud_usage_guard,
    install_cloud_usage_order_index, install_cloud_usage_unit_index)
from ledger_relation_guards import _GUARD_RELATIONS, install_relation_guards  # noqa: F401
from ledger_static_contract import (  # noqa: F401
    STATIC_BASE_COLUMNS, STATIC_SOURCE_COLUMNS, static_contract_ok, static_required_columns,
    static_required_tables)


# AFTER UPDATE OF ... WHEN: only a real change to an indexed column
# rewrites the FTS row (see _install_fts_update_trigger)
_FTS_AU_MARK = "AFTER UPDATE OF body_text, sender_name ON messages"
_FTS_AU_SQL = f"""
  CREATE TRIGGER messages_au
  {_FTS_AU_MARK}
  WHEN old.body_text IS NOT new.body_text
    OR old.sender_name IS NOT new.sender_name
  BEGIN
    UPDATE messages_fts SET body_text=new.body_text,
      sender_name=new.sender_name
    WHERE rowid=old.message_id;
    INSERT INTO messages_fts(rowid, body_text, sender_name)
    SELECT new.message_id, new.body_text, new.sender_name
    WHERE NOT EXISTS(SELECT 1 FROM messages_fts
                     WHERE rowid=new.message_id);
  END"""
# rollup_scan._dirty_project_snapshot names this index with INDEXED BY.
# Keep the line break: sqlite_master stores this text and schema shapes compare it.
ARTIFACTS_LOOKUP_INDEX_SQL = ("CREATE INDEX IF NOT EXISTS idx_artifacts_lookup\n"
                              "            ON artifacts(kind, project_id, message_id);")


def summary_stub_where(prefix: str = "") -> str:
    """Earlier-generation no-claims summary stubs (output or input too large).

    semantic_reprocess._stub_reprocess_sql repeats this exact text so SQLite
    answers it from idx_semantic_summary_stub alone: reading meta for every
    summary walks each row's content overflow pages (6-7 s on a production
    ledger). CASE keeps json_extract away from malformed meta, so an insert
    can never fail on the partial index's own condition. The index leads with
    kind so the planner takes it over (kind, created_at) even before ANALYZE
    has statistics for it."""
    meta = f"CASE WHEN json_valid({prefix}meta) THEN {prefix}meta END"
    return (f"{prefix}kind='semantic_summary' AND json_valid({prefix}meta) "
            f"AND (json_extract({meta},'$.output_overlong')=1 "
            f"OR json_extract({meta},'$.input_oversize')=1) "
            f"AND json_type({meta},'$.summary_meaning_generation') IS NULL")


SUMMARY_STUB_INDEX_SQL = ("CREATE INDEX IF NOT EXISTS idx_semantic_summary_stub "
                          f"ON artifacts(kind, message_id, project_id) WHERE {summary_stub_where()};")


def preflight(db, tables: set[str], *, version: int, schema_version: int):
    """Reject ambiguous existing rows before any persistent change."""
    if version > schema_version:
        raise MigrationError(f"unsupported schema version {version}")
    if {"attachments_v1", "read_marks_v1"} & tables:
        raise MigrationError("interrupted migration requires review")
    errors = {"attachments": "duplicate attachment keys",
              "read_marks": "duplicate read mark keys"}
    for table in KEY_FENCES:
        if table not in tables:
            continue
        cols = {r[1] for r in db.execute(
            f'PRAGMA table_info("{table}")')}
        if _key_fence_breached(db, table, cols):
            raise MigrationError(errors[table])


def initialize(db, *, schema_version: int) -> bool:
    """Migrate owned connections, restoring FK settings even after rollback."""
    row = db.execute("SELECT sql FROM sqlite_schema WHERE name='notification_cards'").fetchone()
    rebuild = row is not None and "'patient_history'" not in row[0]
    foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
    legacy = db.execute("PRAGMA legacy_alter_table").fetchone()[0]
    if db.in_transaction:
        raise MigrationError("schema migration requires an idle connection")
    try:
        if rebuild:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("PRAGMA legacy_alter_table=OFF")
        return _initialize(db, schema_version=schema_version)
    finally:
        if db.in_transaction:
            db.rollback()
        db.execute(f"PRAGMA foreign_keys={foreign_keys}")
        db.execute(f"PRAGMA legacy_alter_table={legacy}")


@contextmanager
def create(db, *, schema_version: int):
    """Commit the first schema and the caller's installation mark together."""
    if db.in_transaction:
        raise MigrationError("schema creation requires an idle connection")
    with db:
        # BEGIN IMMEDIATE itself allocates page 1. Pin the empty read first so
        # a concurrent creator cannot leave us marking an existing database.
        db.execute("BEGIN")
        if db.execute("PRAGMA main.page_count").fetchone()[0]:
            raise MigrationError("ledger is no longer empty")
        yield _initialize(db, schema_version=schema_version, creating=True)


def _team_post_ddl():
    """Track effective sender attributes, not message volume or body edits.

    Reconstruct the previous head from OLD and the first other indexed post.
    Compare it with the actual head after the mutation. A move can affect two
    senders, but a normal upsert which only advances updated_seen does no work.
    No post content or contact labels are copied into the counter table.
    """
    fields = "project_id,sender_id,sender_type"
    labels = "sender_name,organization,profession"
    order = "posted_at_ts DESC,message_id DESC"
    columns = f"{labels},posted_at_ts,message_id"
    watched = f"{fields},{columns},body_state".split(",")
    dirty = " OR ".join(f"OLD.{k} IS NOT NEW.{k}" for k in watched)
    moved = " OR ".join(f"OLD.{k} IS NOT NEW.{k}" for k in fields.split(","))
    ddl = ["""
        CREATE TABLE IF NOT EXISTS team_post_versions(
          project_id INTEGER NOT NULL, sender_id INTEGER NOT NULL, sender_type TEXT NOT NULL,
          version INTEGER NOT NULL, PRIMARY KEY(project_id,sender_id,sender_type)) WITHOUT ROWID;
    """]
    for event, side in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "OLD"), ("UPDATE", "NEW")):
        key = ",".join(f"{side}.{k}" for k in fields.split(","))
        match = f"({fields})=({key})"
        valid = ("body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' "
                 "AND posted_at_ts BETWEEN 1 AND 253402300799")
        condition = f"{side}.project_id>0 AND {side}.sender_id>0 AND {side}.sender_type<>''"
        timing = event
        if event == "UPDATE":
            timing += " OF " + ",".join(watched)
            condition += f" AND ({dirty if side == 'OLD' else moved})"
        condition += (f" AND EXISTS(SELECT 1 FROM patients WHERE project_id={side}.project_id"
                      " AND project_type IN ('medical','patient'))")
        exclude = " AND message_id<>NEW.message_id" if event != "DELETE" else ""
        prior = f"SELECT {columns} FROM messages WHERE {match} AND {valid}{exclude} ORDER BY {order} LIMIT 1"
        if side == "OLD":
            restored = ",".join(f"OLD.{k}" for k in columns.split(","))
            prior = (f"SELECT * FROM ({prior}) UNION ALL SELECT {restored} "
                     f"WHERE OLD.body_state IS NOT 'deleted' AND typeof(OLD.posted_at_ts)='integer' "
                     f"AND OLD.posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY {order} LIMIT 1")
        # A first-ever post is the implicit version zero. A prior deletion
        # already advanced the version, so reappearance cannot reuse an old decision.
        if event == "INSERT":
            condition += f" AND EXISTS({prior})"
        ddl.append(f"""
            CREATE TRIGGER IF NOT EXISTS team_post_{event.lower()}_{side.lower()} AFTER {timing} ON messages
            WHEN {condition} AND
              (SELECT 1,{labels} FROM ({prior})) IS NOT
              (SELECT 1,{labels} FROM messages WHERE {match} AND {valid} ORDER BY {order} LIMIT 1)
            BEGIN
              INSERT INTO team_post_versions({fields},version) VALUES({key},1)
              ON CONFLICT({fields}) DO UPDATE SET version=version+1;
            END;
        """)
    return "".join(ddl)


def _initialize(db, *, schema_version: int, creating=False) -> bool:
    script = partial(ledger_migrations._script, db) if creating else db.executescript
    script("""
        CREATE TABLE IF NOT EXISTS runs(
          run_id INTEGER PRIMARY KEY AUTOINCREMENT,
          started_at REAL, finished_at REAL,
          snapshot_ts INTEGER, status TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS patients(
          project_id INTEGER PRIMARY KEY,
          project_type TEXT, patient_name TEXT, disease TEXT,
          station_name TEXT, url TEXT, group_id INTEGER, group_name TEXT,
          fetch_state TEXT DEFAULT 'pending',
          fetch_reason TEXT,
          last_complete_fetch REAL,
          last_seen REAL, created_at REAL);
        CREATE TABLE IF NOT EXISTS messages(
          message_id INTEGER PRIMARY KEY,
          project_id INTEGER, parent_id INTEGER,
          sender_id INTEGER, sender_name TEXT, sender_type TEXT,
          profession TEXT, organization TEXT,
          posted_at TEXT, posted_at_ts INTEGER, is_unread INTEGER,
          body_html TEXT, body_text TEXT, body_state TEXT,
          content_hash TEXT, reply_count INTEGER,
          first_seen REAL, updated_seen REAL);
        CREATE TABLE IF NOT EXISTS attachments(
          attachment_id INTEGER PRIMARY KEY AUTOINCREMENT,
          message_id INTEGER, file_id TEXT, name TEXT,
          url TEXT, local_path TEXT, bytes INTEGER, sha256 TEXT,
          state TEXT DEFAULT 'pending',
          downloaded_at REAL, created_at REAL);
        CREATE TABLE IF NOT EXISTS notify_outbox(
          event_id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT, project_id INTEGER,
          payload TEXT,            -- sanitized descriptor, never raw bodies
          state TEXT DEFAULT 'pending',
          attempts INTEGER DEFAULT 0,
          next_try REAL,
          accepted_ref TEXT,
          created_at REAL, updated_at REAL);
        CREATE TABLE IF NOT EXISTS read_marks(
          project_id INTEGER, snapshot_ts INTEGER, marked_at REAL,
          status TEXT DEFAULT 'unknown',
          PRIMARY KEY(project_id, snapshot_ts));
        CREATE TABLE IF NOT EXISTS artifacts(
          artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT, project_id INTEGER, message_id INTEGER,
          content TEXT, model TEXT, meta TEXT,
          created_at REAL);
        CREATE TABLE IF NOT EXISTS fetch_jobs(
          job_id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT,            -- 'reply' | 'history'
          project_id INTEGER,
          message_id INTEGER DEFAULT 0,   -- 0 for patient-level jobs
          parent_id INTEGER,
          payload TEXT,         -- json extras (since, page cursor, ...)
          state TEXT DEFAULT 'pending',
          attempts INTEGER DEFAULT 0, next_try REAL,
          created_at REAL, updated_at REAL,
          reason_code TEXT,
          UNIQUE(kind, project_id, message_id));
        """)
    had_fts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='messages_fts'"
    ).fetchone() is not None
    # A newly created FTS table and its backfill must commit together.
    # Otherwise a failed backfill looks already initialized on reopen.
    if not creating:
        db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""
              CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
              USING fts5(body_text, sender_name)""")
        fts = True
    except sqlite3.OperationalError:
        fts = False
    # adds v3 columns first — indexes/triggers depend on them
    ledger_migrations._migrate(db, schema_version=schema_version, fts=fts,
                               fts_created=fts and not had_fts, commit=not creating)
    script(f"""
          CREATE INDEX IF NOT EXISTS idx_patients_name ON patients(patient_name) WHERE patient_name IS NOT NULL;
          CREATE INDEX IF NOT EXISTS idx_messages_project_time
            ON messages(project_id, posted_at_ts);
          CREATE INDEX IF NOT EXISTS idx_messages_team_sender
            ON messages(project_id,sender_id,sender_type,posted_at_ts,message_id);
          {_team_post_ddl()}
          CREATE INDEX IF NOT EXISTS idx_messages_notified
            ON messages(notified_at) WHERE notified_at IS NOT NULL;
          CREATE INDEX IF NOT EXISTS idx_messages_posted_ts
            ON messages(posted_at_ts);
          CREATE INDEX IF NOT EXISTS idx_messages_parent
            ON messages(parent_id);
          CREATE INDEX IF NOT EXISTS idx_messages_thread_time
            ON messages(project_id, COALESCE(parent_id,message_id), posted_at_ts);
          {ARTIFACTS_LOOKUP_INDEX_SQL}
          CREATE INDEX IF NOT EXISTS idx_requests_source_msg
            ON requests(source_message_id);
          CREATE INDEX IF NOT EXISTS idx_artifacts_kind_msg
            ON artifacts(kind, message_id);
          CREATE INDEX IF NOT EXISTS idx_artifacts_kind_created
            ON artifacts(kind, created_at);
          CREATE INDEX IF NOT EXISTS idx_artifacts_extract_recent
            ON artifacts(kind, artifact_id) WHERE kind='extract_llm';
          CREATE INDEX IF NOT EXISTS idx_artifacts_extract_probe
            ON artifacts(message_id,
              json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.extract_version'),
              json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.hash'),
              COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.error'),0),
              COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.invalidated'),0),
              json_type(CASE WHEN json_valid(meta) THEN meta END,'$.inference_engine_version'),
              json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.inference_engine_version'),
              json_valid(meta),
              json_valid(content),
              json_type(CASE WHEN json_valid(content) THEN content END),
              json_type(CASE WHEN json_valid(meta) THEN meta END),
              project_id, kind)
            WHERE kind='extract_llm';
          CREATE INDEX IF NOT EXISTS idx_artifacts_project
            ON artifacts(project_id);
          CREATE INDEX IF NOT EXISTS idx_artifacts_message
            ON artifacts(message_id) WHERE message_id IS NOT NULL;
          CREATE INDEX IF NOT EXISTS idx_rollup_jobs_project
            ON fetch_jobs(project_id) WHERE kind IS NOT 'extract_claim';
          CREATE INDEX IF NOT EXISTS idx_rollup_jobs_message
            ON fetch_jobs(message_id) WHERE kind IS NOT 'extract_claim';
          {SUMMARY_STUB_INDEX_SQL}
          CREATE INDEX IF NOT EXISTS idx_fetch_jobs_pending_due
            ON fetch_jobs(kind, next_try) WHERE state='pending';
          CREATE UNIQUE INDEX IF NOT EXISTS uq_semantic_intake_hold
            ON artifacts(kind, project_id, model, meta)
            WHERE kind='semantic_intake_hold_v1';
          CREATE INDEX IF NOT EXISTS idx_semantic_intake_hold_root
            ON artifacts(kind, project_id, model)
            WHERE kind='semantic_intake_hold_v1';
          CREATE INDEX IF NOT EXISTS idx_semantic_intake_hold_epoch
            ON artifacts(artifact_id)
            WHERE kind='semantic_intake_hold_v1';
          CREATE INDEX IF NOT EXISTS idx_semantic_intake_hold_project_epoch
            ON artifacts(project_id, artifact_id)
            WHERE kind='semantic_intake_hold_v1';
          CREATE INDEX IF NOT EXISTS idx_semantic_intake_release_epoch
            ON artifacts(artifact_id)
            WHERE kind IN ('semantic_intake_released_v1','semantic_intake_release_receipt_v1');
          CREATE INDEX IF NOT EXISTS idx_semantic_intake_release_project_epoch
            ON artifacts(project_id, artifact_id)
            WHERE kind IN ('semantic_intake_released_v1','semantic_intake_release_receipt_v1');
          CREATE UNIQUE INDEX IF NOT EXISTS uq_semantic_intake_release_request
            ON artifacts(kind, project_id, model)
            WHERE kind='semantic_intake_release_receipt_v1';
          CREATE INDEX IF NOT EXISTS idx_semantic_intake_unstored_epoch
            ON fetch_jobs(job_id) WHERE kind='semantic_intake_unstored_v1';
          CREATE INDEX IF NOT EXISTS idx_attachments_pending
            ON attachments(attachment_id) WHERE state='pending';
          CREATE INDEX IF NOT EXISTS idx_outbox_due_states
            ON notify_outbox(event_id) WHERE state IN ('pending','failed');
          CREATE INDEX IF NOT EXISTS idx_outbox_kind_created
            ON notify_outbox(kind, created_at);
          CREATE INDEX IF NOT EXISTS idx_outbox_pending_new_message_due
            ON notify_outbox(kind, next_try)
            WHERE kind='new_messages'
              AND state IN ('pending','failed')
              AND next_try IS NOT NULL;
          CREATE INDEX IF NOT EXISTS idx_fetch_jobs_failed_recent
            ON fetch_jobs(updated_at, kind) WHERE state='failed';
          CREATE UNIQUE INDEX IF NOT EXISTS uq_attachments_msg_file
            ON attachments(message_id, file_id);
          CREATE INDEX IF NOT EXISTS idx_messages_reply_first_seen
            ON messages(first_seen) WHERE parent_id IS NOT NULL;
          CREATE INDEX IF NOT EXISTS idx_messages_reply_open
            ON messages(parent_id, project_id) WHERE parent_id IS NOT NULL
              AND (body_state IS NULL OR body_state NOT IN ('full','deleted'));
          CREATE INDEX IF NOT EXISTS idx_nrenders_state_updated
            ON notification_renders(state, updated_at);
          CREATE INDEX IF NOT EXISTS idx_nrenders_spec_json_gc
            ON notification_renders(updated_at, delivery_id)
            WHERE spec_json IS NOT NULL;
          CREATE INDEX IF NOT EXISTS idx_nrenders_spec_file_gc
            ON notification_renders(updated_at, delivery_id)
            WHERE state IN ('delivered','not_sent','cancelled')
              AND spec_published=1 AND parts_state!='pending';
          CREATE INDEX IF NOT EXISTS idx_nrenders_spec_published
            ON notification_renders(delivery_id) WHERE spec_published=1;
          CREATE INDEX IF NOT EXISTS idx_nparts_pending
            ON notification_render_parts(delivery_id) WHERE state='pending';
          CREATE INDEX IF NOT EXISTS idx_nparts_state_delivery
            ON notification_render_parts(state, delivery_id);
          CREATE INDEX IF NOT EXISTS idx_nrenders_state_delivery
            ON notification_renders(state, delivery_id);
          CREATE INDEX IF NOT EXISTS idx_nrenders_delivered_scope_rev
            ON notification_renders(card_id, transport, profile, application_id,
                                    guild_id, team_id, channel_id, render_rev)
            WHERE state='delivered';
          CREATE INDEX IF NOT EXISTS idx_nattempts_unsettled_created
            ON notification_delivery_attempts(created_at, delivery_id)
            WHERE state IN ('granted','unknown');
        """)
    if fts:
        db.execute("""
              CREATE TRIGGER IF NOT EXISTS messages_ai
              AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, body_text, sender_name)
                VALUES (new.message_id, new.body_text, new.sender_name);
              END;
            """)
        _install_fts_update_trigger(db)
    # Only _migrate moves user_version, within the migration transaction.
    return fts


def _install_fts_update_trigger(db) -> None:
    """Keep messages_fts in step with indexed columns only.

        Re-observing a stored post rewrites updated_seen/reply_count on
        every tick; a column-less AFTER UPDATE trigger rewrote its FTS row
        each time. The trigger fires only when body_text or sender_name
        really changed. A DB from before this rule carries the old
        trigger, which is replaced in one transaction (additive DDL,
        schema version unchanged; an older writer keeps the new one
        through its CREATE TRIGGER IF NOT EXISTS)."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' "
            "AND name='messages_au'").fetchone()
    if row is not None and _FTS_AU_MARK in (row[0] or ""):
        return
    own_transaction = not db.in_transaction
    if own_transaction:
        db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("DROP TRIGGER IF EXISTS messages_au")
        db.execute(_FTS_AU_SQL)
        if own_transaction:
            db.commit()
    except BaseException:
        db.rollback()
        raise


