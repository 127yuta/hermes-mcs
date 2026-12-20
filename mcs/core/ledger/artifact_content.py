"""Store large analysis results compressed in artifacts.content and read either form back as the exact text.

A compressed value is a BLOB: ``MAGIC`` + the decoded UTF-8 byte length as 10 ASCII digits + one
zlib stream. Plain TEXT rows stay valid next to it, so readers call :func:`text` on the raw column
value right before parsing and see the original string, character for character. SQL that has to
bound or measure ``content`` without decoding it uses :func:`stored_bytes_sql` and
:func:`unsafe_sql`, which read the declared length from the header.

This module is outside the fingerprinted pipeline modules (``semantic_candidate._MODULES`` and
``extract_llm_source_contract._LOADED_SOURCE_PATHS``): its constants can change without
invalidating stored analysis results, and those modules import it only as ``artifact_content``.
"""
import zlib

MAGIC = b"MCZ1"
HEADER_BYTES = len(MAGIC) + 10
# Only rows this large are worth a BLOB, and only when they shrink to MAX_RATIO or less.
MIN_TEXT_BYTES = 1024
MAX_RATIO = 0.8
# The largest decoded text a reader accepts. encode() leaves larger text as TEXT, so every
# BLOB it writes stays readable; a declared length above it is refused before inflating.
MAX_TEXT_BYTES = 64 * 1024 * 1024
# Kinds whose new rows are written compressed. Readers decode every kind regardless.
ENCODE_KINDS = frozenset({"semantic_facts", "semantic_extraction_chunk", "semantic_summary",
                          "semantic_summary_chunk", "semantic_candidate", "semantic_drain_run"})
MIGRATION_BATCH_ROWS = 300
MIGRATION_BATCH_BYTES = 4 * 1024 * 1024

_MAGIC_SQL = "x'4d435a31'"
_DIGITS_HEX_GLOB = "'" + "3[0-9]" * 10 + "'"


class ContentError(ValueError):
    """A compressed value that cannot be decoded to exactly its declared text."""


def _compress(content):
    """The BLOB form of ``content``, or None when it must stay TEXT."""
    if type(content) is not str or "\x00" in content:
        # TEXT keeps the SQL NUL check of the patient readers meaningful.
        return None
    try:
        raw = content.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if not MIN_TEXT_BYTES <= len(raw) <= MAX_TEXT_BYTES:
        return None
    blob = MAGIC + b"%010d" % len(raw) + zlib.compress(raw, 6)
    return blob if len(blob) <= len(raw) * MAX_RATIO else None


def encode(kind, content):
    """The value to store for ``kind``: a BLOB for a compressible text of an ENCODE_KINDS kind, else ``content``."""
    if kind not in ENCODE_KINDS:
        return content
    blob = _compress(content)
    return content if blob is None else blob


def is_encoded(value) -> bool:
    """Whether a raw column value is in the compressed form (by its magic, not its contents)."""
    return type(value) is bytes and value[:len(MAGIC)] == MAGIC


def decode(value, max_bytes=MAX_TEXT_BYTES) -> str:
    """The exact text of a compressed value; ContentError when it is malformed, oversize or not that text."""
    if not is_encoded(value):
        raise ContentError("artifact_content_not_encoded")
    header = value[len(MAGIC):HEADER_BYTES]
    if len(header) != 10 or not header.isdigit():
        raise ContentError("artifact_content_header_invalid")
    declared = int(header)
    if declared > max_bytes:
        raise ContentError("artifact_content_oversize")
    inflater = zlib.decompressobj()
    try:
        # One byte past the declared length proves a longer stream without inflating all of it.
        raw = inflater.decompress(value[HEADER_BYTES:], declared + 1)
    except zlib.error:
        raise ContentError("artifact_content_corrupt") from None
    if (len(raw) != declared or not inflater.eof or inflater.unconsumed_tail
            or inflater.unused_data):
        raise ContentError("artifact_content_corrupt")
    try:
        result = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ContentError("artifact_content_corrupt") from None
    if "\x00" in result:
        raise ContentError("artifact_content_corrupt")
    return result


def text(value, max_bytes=MAX_TEXT_BYTES):
    """The stored text of a raw ``artifacts.content`` value.

    A TEXT value, None and a BLOB without the magic come back unchanged. A compressed value
    comes back as its exact original text, or None when it cannot be decoded: every reader
    already treats a value it cannot parse as an unreadable row."""
    if not is_encoded(value):
        return value
    try:
        return decode(value, max_bytes)
    except ContentError:
        return None


def json_text(value, max_bytes=MAX_TEXT_BYTES):
    """Like :func:`text` for readers that parse JSON, but a value it cannot decode becomes ``""``.

    ``""`` fails the same JSON parse an unreadable TEXT row fails, without the TypeError
    of parsing None."""
    result = text(value, max_bytes)
    return "" if result is None and value is not None else result


def encoded_sql(column):
    """SQL that is true for a compressed value of ``column`` (a BLOB with the magic)."""
    return f"(typeof({column})='blob' AND substr({column},1,4)={_MAGIC_SQL})"


def _declared_sql(column):
    """The header is ASCII even in a UTF-16 database, where a direct blob cast misreads it."""
    header = f"substr({column},5,10)"
    # Each ASCII digit is 0x30..0x39. Take its low nibble only on UTF-16 ledgers.
    digits = "||".join(f"substr(hex({header}),{i},1)" for i in range(2, 21, 2))
    return f"CAST(CASE WHEN octet_length('x')=1 THEN {header} ELSE {digits} END AS INTEGER)"


def stored_bytes_sql(column):
    """SQL for the bytes a reader materializes, using the declared length of a compressed value."""
    return f"CASE WHEN {encoded_sql(column)} THEN {_declared_sql(column)} ELSE octet_length({column}) END"


def unsafe_plain_sql(column, limit):
    """Bound the stored field before checking for NUL characters in text or zero bytes in a BLOB."""
    return (f"CASE WHEN octet_length({column})>{int(limit)} THEN 1 "
            f"WHEN typeof({column})='text' AND octet_length('x')=2 THEN instr({column},char(0))>0 "
            f"WHEN instr(CAST({column} AS BLOB),x'00')>0 THEN 1 ELSE 0 END")


def unsafe_sql(column, limit):
    """Bound both the stored size and declared size. Check NUL in compressed values on decode."""
    return (f"CASE WHEN {encoded_sql(column)} THEN CASE "
            f"WHEN octet_length({column})>{int(limit)} THEN 1 "
            f"WHEN NOT (hex(substr({column},5,10)) GLOB {_DIGITS_HEX_GLOB}) THEN 1 "
            f"WHEN {_declared_sql(column)}>{int(limit)} THEN 1 ELSE 0 END "
            f"ELSE {unsafe_plain_sql(column, limit)} END")


def check_kinds(kinds, decode_rows=False):
    """The kinds a migration may visit; compressing is refused for a kind this version does not write compressed."""
    kinds = tuple(kinds)
    if not kinds or any(type(kind) is not str or not kind for kind in kinds) or len(set(kinds)) != len(kinds):
        raise ValueError("artifact_compress_kinds_invalid")
    if not decode_rows and not set(kinds) <= ENCODE_KINDS:
        # Existing rows are compressed only for kinds this version also writes compressed.
        raise ValueError("artifact_compress_kind_not_enabled")
    return kinds


def migration_plan(db, kinds, *, decode_rows=False) -> dict:
    """Count the rows and stored bytes a migration would visit, per kind, without reading any content."""
    kinds = check_kinds(kinds, decode_rows)
    form = (encoded_sql("content") if decode_rows
            else f"typeof(content)='text' AND octet_length(content)>={MIN_TEXT_BYTES}")
    out = {}
    for kind in kinds:
        rows, stored = db.execute(
            f"SELECT COUNT(*),COALESCE(SUM(octet_length(content)),0) FROM artifacts "
            f"WHERE kind=? AND {form}", (kind,)).fetchone()
        out[kind] = {"rows": rows, "bytes": stored}
    return out


def check_cursor(after_id):
    """A resume point must fit SQLite's signed row ID, including the initial zero."""
    if type(after_id) is not int or not 0 <= after_id < 2**63:
        raise ValueError("artifact_compress_cursor_invalid")


def migrate_batch(db, kinds, *, decode_rows=False, after_id=0,
                  max_rows=MIGRATION_BATCH_ROWS, max_bytes=MIGRATION_BATCH_BYTES) -> dict:
    """Rewrite one short batch of rows after ``after_id`` in one write transaction.

    Encoding compresses TEXT rows of ``kinds`` that shrink enough; decoding writes compressed
    rows back as their text. Each row is written only after its new value is proven to read
    back as the old text, and only while the row still holds the value read (a concurrent
    rewrite is skipped as a conflict). Rows that stay as they are count as ``kept``; a
    row that cannot be decoded is left untouched as ``unreadable``. Repeating a
    batch, or the whole migration, changes nothing more."""
    kinds = check_kinds(kinds, decode_rows)
    check_cursor(after_id)
    stats = {"rewritten": 0, "kept": 0, "conflict": 0, "unreadable": 0,
             "bytes_before": 0, "bytes_after": 0}
    marks = ",".join("?" for _ in kinds)
    form = encoded_sql("content") if decode_rows else "typeof(content)='text'"
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        # Read TEXT as bytes: one malformed legacy value must not abort the entire fetch.
        # SQLite casts to the database encoding, which need not be UTF-8.
        encoding = None if decode_rows else db.execute("PRAGMA encoding").fetchone()[0]
        # Rows are fetched one at a time until the byte budget is spent, so one batch never
        # reads or holds more than about max_bytes (plus one row) under the write lock.
        cursor = db.execute(
            f"SELECT artifact_id,kind,CAST(content AS BLOB) FROM artifacts WHERE kind IN ({marks}) "
            f"AND artifact_id>? AND {form} ORDER BY artifact_id LIMIT ?",
            (*kinds, after_id, max_rows))
        rows, read, exhausted = [], 0, False
        try:
            while read < max_bytes:
                row = cursor.fetchone()
                if row is None:
                    exhausted = True
                    break
                rows.append(row)
                read += len(row[2])
        finally:
            cursor.close()
        last_id = after_id
        for artifact_id, kind, old in rows:
            last_id = artifact_id
            if decode_rows:
                try:
                    new = decode(old)
                except ContentError:
                    stats["unreadable"] += 1
                    continue
                stored = "typeof(content)='blob'"
            else:
                try:
                    old = old.decode(encoding)
                except UnicodeDecodeError:
                    stats["unreadable"] += 1
                    continue
                new = _compress(old)
                if new is None:
                    stats["kept"] += 1
                    continue
                if decode(new) != old:
                    raise ContentError("artifact_content_roundtrip_mismatch")
                stored = "typeof(content)='text'"
            changed = db.execute(
                f"UPDATE artifacts SET content=? WHERE artifact_id=? AND kind=? AND {stored} AND content=?",
                (new, artifact_id, kind, old)).rowcount
            if changed != 1:
                stats["conflict"] += 1
                continue
            stats["rewritten"] += 1
            stats["bytes_before"] += len(old) if isinstance(old, bytes) else len(old.encode("utf-8"))
            stats["bytes_after"] += len(new) if isinstance(new, bytes) else len(new.encode("utf-8"))
    stats["next_after_id"] = last_id
    stats["done"] = exhausted and len(rows) < max_rows
    return stats
