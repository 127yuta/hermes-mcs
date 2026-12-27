"""Freeze only the care-board generator's fictional chat snapshot, entirely in memory."""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


_PATIENTS = [(101, "デモ 花子"), (102, "サンプル 太郎"), (103, "テスト さくら")]
_MESSAGES = [(mid, pid, "合成デモ事業所") for mid, pid in enumerate([101] * 7 + [102, 103], 1)]
# The browser opens the board eight minutes after the latest post (scenarios.populate).
_PUBLISH_DELAY = 8 * 60
# The publisher also creates empty operational tables. They must stay empty in a public fixture.
_POPULATED = frozenset("""
    patients messages attachments artifacts message_revisions message_metadata snapshot_meta
    message_acquisition message_acquisition_state patient_message_stats ledger_relation_audit
    ledger_relation_guards ledger_relation_recount cloud_usage_guard notification_outbox_idempotency_scan
    sqlite_schema sqlite_sequence
""".split())
_OPTIONAL_SEARCH_TABLES = frozenset({"search_text_index"})


def _check_fixture(db):
    """An additional identity check after the builder has verified the release and generator path."""
    if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("invalid_seed_integrity")
    optional = {}
    for _, name, kind, *_ in db.execute("PRAGMA main.table_list"):
        if name in _OPTIONAL_SEARCH_TABLES:
            optional[name] = kind
            continue
        if kind == "virtual" and name != "messages_fts":
            raise ValueError("unexpected_seed_table")
        if kind == "table" and name not in _POPULATED:
            if not name.isidentifier() or db.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone():
                raise ValueError("unexpected_seed_table")
    if optional:
        if set(optional) != _OPTIONAL_SEARCH_TABLES or optional["search_text_index"] != "table":
            raise ValueError("unexpected_seed_table")
        rows = db.execute("SELECT singleton,generation_id,format,fold,state,elapsed_s "
                          "FROM search_text_index").fetchall()
        generation = db.execute("SELECT generation_id FROM snapshot_meta").fetchone()
        if (len(rows) != 1 or generation is None or rows[0][0] != 1 or rows[0][1] != generation[0]
                or rows[0][2] != 0 or rows[0][3] != "" or rows[0][4] != "skipped_small"
                or type(rows[0][5]) not in (int, float) or rows[0][5] < 0):
            raise ValueError("unexpected_seed_table")

    def expect(query, rows):
        if db.execute(query).fetchall() != rows:
            raise ValueError("unexpected_seed_identity")

    expect("SELECT project_id,patient_name FROM patients ORDER BY project_id", _PATIENTS)
    expect("SELECT 1 FROM patients WHERE url IS NOT NULL OR karte_id IS NOT NULL", [])
    expect("SELECT message_id,project_id,organization FROM messages ORDER BY message_id", _MESSAGES)
    expect("SELECT 1 FROM messages WHERE typeof(posted_at_ts)!='integer' OR posted_at_ts<=0", [])
    expect("SELECT message_id FROM messages WHERE posted_at_ts=(SELECT max(posted_at_ts) FROM messages)", [(7,)])
    expect("SELECT message_id,name,state,url,local_path FROM attachments", [(7, "合成_訪問記録.pdf", "withdrawn", None, None)])
    expect("SELECT message_id,seq FROM message_revisions ORDER BY seq", [(7, 1), (7, 2)])
    expect("SELECT message_id,source FROM message_metadata", [(7, "capture")])
    expect("SELECT kind,count(*) FROM artifacts GROUP BY kind ORDER BY kind",
           [("canonical_projection", 9), ("extract_v1", 9), ("inference_dependency_loss", 1)])
    expect("SELECT singleton FROM snapshot_meta", [(1,)])
    return db.execute("SELECT max(posted_at_ts) FROM messages").fetchone()[0]


@contextmanager
def _memory_db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.execute("PRAGMA temp_store=MEMORY")
        yield db


@contextmanager
def _open_seed(payload):
    # Reject WAL snapshots, truncated images and unrelated trailing bytes before SQLite sees them.
    size = int.from_bytes(payload[16:18], "big")
    page_size = 65536 if size == 1 else size
    if (payload[:16] != b"SQLite format 3\0" or payload[18:20] != b"\x01\x01"
            or page_size * int.from_bytes(payload[28:32], "big") != len(payload)):
        raise ValueError("invalid_seed_image")
    try:
        with _memory_db() as db:
            db.deserialize(payload)
            db.execute("PRAGMA query_only=ON")
            yield db, _check_fixture(db)
    except (sqlite3.Error, UnicodeError):
        raise ValueError("invalid_seed_database") from None


def _generation(db):
    """Bind the generation to the schema and records, without hashing the generation itself."""
    digest = hashlib.sha256()
    for statement in db.iterdump():
        if not statement.startswith('INSERT INTO "snapshot_meta" '):
            digest.update(statement.encode())
            digest.update(b"\n")
    return str(uuid.UUID(bytes=digest.digest()[:16], version=8))


def _freeze(db, latest):
    # The handover edits the latest post (7) after the first 15 artifacts, before artifact 16.
    # Keep both revisions and all projections in order, including the superseded ones.
    # Never invoke application triggers during clock replacement. This connection setting
    # is not persisted in the published snapshot.
    db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
    with db:
        db.execute("UPDATE messages SET first_seen=posted_at_ts,updated_seen=posted_at_ts + (message_id=7)*60")
        db.execute("UPDATE artifacts SET created_at=? + 4*artifact_id - 1", (latest,))
        db.execute("UPDATE message_revisions SET observed_at=? + (seq-1)*60", (latest,))
        db.execute("UPDATE message_metadata SET checked_at=?", (latest + 60,))
        db.execute("UPDATE ledger_relation_recount SET counted_at=?", (latest,))
        db.execute("UPDATE cloud_usage_guard SET audited_at=?", (latest,))
        db.execute("UPDATE snapshot_meta SET generated_at=?,generation_id=?", (latest + _PUBLISH_DELAY, str(uuid.NIL)))
    # Rebuild pages to discard stale values in free space and indexes. The backup into a fresh
    # in-memory database also isolates the output header from the publisher's transaction history.
    db.execute("VACUUM")
    with db:
        db.execute("UPDATE snapshot_meta SET generation_id=?", (_generation(db),))


def _check_generation(db, latest):
    generation, stamp = db.execute("SELECT generation_id,generated_at FROM snapshot_meta").fetchone()
    if stamp != latest + _PUBLISH_DELAY or generation != _generation(db):
        raise ValueError("invalid_seed_generation")


def validate_seed(payload: bytes) -> None:
    """Check a normalized seed without changing any tables or opening a path from the archive."""
    with _open_seed(payload) as (db, latest):
        _check_generation(db, latest)


# This content was reviewed independently of the archive manifest. Exclude only the publisher
# clock fields replaced in _freeze. A new non-empty column needs a review before distribution.
_FICTIONAL_CONTENT = {
    # Original releases, with the service schedule in post 9.
    "92fffd84cdeeaaa0427b2c8ba7fa06c33715bf9c2a89f7a61945c550fd82e9a9",
    # The same fixture with post 9 reporting a stay, its summary and the two source hashes.
    "5a74ee8b3ce45eda11c823af21a4aba85cfc8cdc6af939d7957fdd7ac26e5ccb",
}
_VOLATILE = {
    ("messages", "first_seen"), ("messages", "updated_seen"),
    ("artifacts", "created_at"), ("message_revisions", "observed_at"),
    ("message_metadata", "checked_at"), ("ledger_relation_recount", "counted_at"),
    ("cloud_usage_guard", "audited_at"),
}


def _fiction_rows(db):
    records = {}
    for table in sorted(_POPULATED - {"sqlite_schema", "sqlite_sequence", "snapshot_meta"}):
        result = db.execute(f'SELECT * FROM "{table}"')
        names = [col[0] for col in result.description]
        rows = []
        for row in result:
            fields = {}
            for name, value in zip(names, row):
                if (table, name) in _VOLATILE:
                    if type(value) not in (int, float):
                        raise ValueError("unexpected_seed_time")
                elif value is not None:
                    fields[name] = value
            rows.append(json.dumps(fields, separators=(",", ":"), sort_keys=True))
        if rows:
            records[table] = sorted(rows)
    return records


def verify_public_seed(payload: bytes) -> None:
    """A self-consistent generation alone cannot establish that the contents are the approved fiction."""
    with _open_seed(payload) as (db, latest):
        try:
            digest = hashlib.sha256(json.dumps(_fiction_rows(db), separators=(",", ":")).encode()).hexdigest()
        except TypeError:
            raise ValueError("unexpected_seed_content") from None
        if digest not in _FICTIONAL_CONTENT:
            raise ValueError("unexpected_seed_content")
        _check_generation(db, latest)


def _drop_optional_search_index(db):
    db.execute("DROP TABLE IF EXISTS search_text_index")


def seed_bytes(snapshot: Path) -> bytes:
    """Read the generator's published fixture, never opening the original file through SQLite."""
    if (snapshot.parts[-3:] != ("fixture", "public", "ledger-snapshot.db")
            or any(path.is_symlink() for path in (snapshot, snapshot.parent, snapshot.parent.parent))
            or not snapshot.is_file() or snapshot.stat().st_nlink != 1):
        raise ValueError("unexpected_seed_path")
    with _open_seed(snapshot.read_bytes()) as (source, latest), _memory_db() as db:
        source.backup(db)
        _drop_optional_search_index(db)
        _freeze(db, latest)
        with _memory_db() as packed:
            db.backup(packed)
            payload = packed.serialize()
    validate_seed(payload)
    return payload
