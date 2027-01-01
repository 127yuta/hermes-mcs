"""患者の写真・書類: 実体は内容のハッシュの名前で data/homecare_files/ に置き、台帳の行が指す。"""
from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path

import homecare_links
import homecare_settings
import homecare_states
from homecare_content import MAX_SIZE, read_verified
from homecare_records import InvalidFields, calendar_date, record_id, require_actor, text_field
from homecare_store import audit
from homecare_store import connect as connect_store
from homecare_store import transaction
from mcs_util import positive

KINDS = {"directions": "行き方", "document": "書類", "other": "その他"}
MIMES = {"jpeg": "image/jpeg", "png": "image/png", "pdf": "application/pdf"}
# Provisional ceilings until the owner decides (#649 preparation task): 10 MiB a file, 20 live files a patient.
MAX_PER_PATIENT = 20


def rules():
    """The same upload rules apply to all forms that save patient documents."""
    return {"kinds": KINDS, "types": MIMES, "max_bytes": MAX_SIZE, "limit": MAX_PER_PATIENT}


def root_for(db):
    """The files directory beside the database this connection opened."""
    row = db.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()
    if row is None or not row["file"]:
        raise RuntimeError("homecare database without a file")
    return Path(row["file"]).resolve().parent / "homecare_files"


def _jpeg_strip(data):
    """JPEG without APP1..APP15/COM segments and without trailing garbage; ``(cleaned, orientation)``.

    Orientation is read from the Exif APP1 before it is dropped, so the screen can turn the picture instead.
    The image ends at its first EOI: concatenated pictures (phone MPF, gain maps) are dropped with the
    trailing garbage, because their metadata segments cannot otherwise be stripped.
    """
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("bad_format")
    out = bytearray(data[:2])
    pos = 2
    orientation = 1
    end = len(data)
    scan = False
    scanned = False
    ended = False
    while pos < end:
        if scan:
            # Entropy-coded data copies verbatim up to the first real marker: a stuffed FF00 is a data
            # byte, FFD0..FFD7 are restart markers, and a run of FF bytes is fill before the marker,
            # so none of them ends the scan.
            start = pos
            while True:
                ff = data.find(b"\xff", pos, end)
                if ff < 0 or ff + 1 >= end:
                    raise ValueError("bad_format")
                following = data[ff + 1]
                if following == 0xFF:
                    pos = ff + 1
                    continue
                if following == 0x00 or 0xD0 <= following <= 0xD7:
                    pos = ff + 2
                    continue
                out += data[start:ff]
                pos = ff
                scan = False
                break
            continue
        if data[pos] != 0xFF or pos + 2 > end:
            raise ValueError("bad_format")
        if data[pos + 1] == 0xFF:  # fill byte before the marker: kept, but never read as the marker
            out += data[pos:pos + 1]
            pos += 1
            continue
        marker = data[pos + 1]
        if marker == 0xD9:  # end of image: the first one closes the stored bytes
            out += data[pos:pos + 2]
            pos += 2
            ended = True
            break
        if marker in (0x01,) or 0xD0 <= marker <= 0xD7:
            out += data[pos:pos + 2]
            pos += 2
            continue
        if pos + 4 > end:
            raise ValueError("bad_format")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if length < 2 or pos + 2 + length > end:
            raise ValueError("bad_format")
        payload = data[pos + 4:pos + 2 + length]
        if marker == 0xDA:  # start of scan: the compressed stream follows verbatim
            out += data[pos:pos + 2 + length]
            pos += 2 + length
            scan = True
            scanned = True
            continue
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            orientation = _exif_orientation(payload[6:]) or orientation
        if not (0xE1 <= marker <= 0xEF or marker == 0xFE):
            out += data[pos:pos + 2 + length]
        pos += 2 + length
    if not scanned or not ended:
        raise ValueError("bad_format")
    return bytes(out), orientation


def _exif_orientation(tiff):
    """The Orientation value of an Exif TIFF header, or None when absent or unreadable."""
    if len(tiff) < 8:
        return None
    endian = {"II": "little", "MM": "big"}.get(tiff[:2].decode("latin1", "replace"))
    if endian is None or int.from_bytes(tiff[2:4], endian) != 42:
        return None
    ifd = int.from_bytes(tiff[4:8], endian)
    if ifd + 2 > len(tiff):
        return None
    count = int.from_bytes(tiff[ifd:ifd + 2], endian)
    for n in range(count):
        entry = ifd + 2 + n * 12
        if entry + 12 > len(tiff):
            return None
        tag = int.from_bytes(tiff[entry:entry + 2], endian)
        if tag == 0x0112:
            value = int.from_bytes(tiff[entry + 8:entry + 10], endian)
            return value if 1 <= value <= 8 else None
    return None


_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}


def _png_strip(data):
    """PNG without text/exif/time chunks and without trailing garbage."""
    signature = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(signature):
        raise ValueError("bad_format")
    out = bytearray(signature)
    pos = len(signature)
    while True:
        if pos + 8 > len(data):
            raise ValueError("bad_format")
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        end = pos + 8 + length + 4
        if end > len(data):
            raise ValueError("bad_format")
        if kind not in _PNG_DROP:
            out += data[pos:end]
        pos = end
        if kind == b"IEND":
            return bytes(out)  # anything after IEND is trailing garbage and never stored


def _pdf_check(data, kind):
    if kind != "document":
        # the embedded information of a PDF cannot be stripped with the standard library,
        # so only the document kind may carry one
        raise ValueError("pdf_document_only")
    if len(data) < 5 or not data.startswith(b"%PDF-"):
        raise ValueError("bad_format")
    return data


def clean(data, kind):
    """``(bytes, format, orientation)`` of an upload validated by its leading bytes, stripped of embedded metadata."""
    if not isinstance(data, bytes) or not data:
        raise ValueError("bad_format")
    if len(data) > MAX_SIZE:
        raise ValueError("file_too_large")
    if data[:2] == b"\xff\xd8":
        cleaned, orientation = _jpeg_strip(data)
        return cleaned, "jpeg", orientation
    if data.startswith(b"\x89PNG"):
        return _png_strip(data), "png", 1
    if data.startswith(b"%PDF-"):
        return _pdf_check(data, kind), "pdf", 1
    raise ValueError("bad_format")


def _validate_add_fields(values):
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = []
    patient_id = record_id(values.get("patient_id"))
    if patient_id is None:
        bad.append("patient_id")
    kind = values.get("kind")
    if kind not in KINDS:
        bad.append("kind")
    title = text_field(values, bad, "title", 100, required=True)
    taken_on = values.get("taken_on") or ""
    if taken_on and not calendar_date(taken_on):
        bad.append("taken_on")
    replaces = values.get("replaces")
    if replaces is not None and not positive(replaces):
        bad.append("replaces")
    if bad:
        raise InvalidFields(sorted(set(bad)))
    return patient_id, kind, title, taken_on, replaces


def _prepare_add(db, values, content, *, actor, allowed=None):
    require_actor(db, actor)
    patient_id, kind, title, taken_on, replaces = _validate_add_fields(values)
    homecare_links.require_patient_scope(db, patient_id, allowed)
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")
    cleaned, fmt, orientation = clean(content, kind)
    live = db.execute(
        "SELECT count(*) AS n FROM patient_files WHERE patient_id=? AND withdrawn_at IS NULL",
        (patient_id,)).fetchone()["n"]
    if live >= MAX_PER_PATIENT:
        raise ValueError("too_many_files")
    digest = hashlib.sha256(cleaned).hexdigest()
    root = root_for(db)
    return patient_id, kind, title, taken_on, replaces, cleaned, fmt, orientation, digest, root


def add_tx(db, values, content, *, actor, _prepared=None):
    """The checked file registration inside a caller's transaction; identical content is stored once."""
    if not db.in_transaction:
        raise RuntimeError("file write outside transaction")
    if _prepared is None:
        patient_id, kind, title, taken_on, replaces, cleaned, fmt, orientation, digest, root = _prepare_add(
            db, values, content, actor=actor)
    else:
        patient_id, kind, title, taken_on, replaces, cleaned, fmt, orientation, digest, root = _prepared
        require_actor(db, actor)
        if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
            raise ValueError("not_found")
        live = db.execute(
            "SELECT count(*) AS n FROM patient_files WHERE patient_id=? AND withdrawn_at IS NULL",
            (patient_id,)).fetchone()["n"]
        if live >= MAX_PER_PATIENT:
            raise ValueError("too_many_files")
    event = homecare_states.require_record_action("core.file", "new", "file.upload")
    floor = homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, "core.security.upload_free_floor_mb")
    if floor is None:
        raise ValueError("upload_floor_invalid")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not enough_free(root, len(cleaned), floor_mb=floor):
        raise ValueError("disk_full")
    if replaces is not None:
        target = db.execute(
            "SELECT patient_id, withdrawn_at FROM patient_files WHERE file_id=?", (replaces,)).fetchone()
        if target is None or target["patient_id"] != patient_id:
            raise InvalidFields(["replaces"])
        if target["withdrawn_at"] is not None:
            raise ValueError("replaces_withdrawn")
    _store(root, digest, cleaned)
    now = time.time()
    file_id = db.execute(
        "INSERT INTO patient_files(patient_id,kind,title,taken_on,format,size,sha256,orientation,added_by,added_at,replaces)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (patient_id, kind, title, taken_on, fmt, len(cleaned), digest, orientation, actor, now, replaces)).lastrowid
    audit(db, actor, event, file_id, None,
          {"patient_id": patient_id, "kind": kind, "title": title, "format": fmt, "size": len(cleaned),
           "sha256": digest, "replaces": replaces})
    return {"file_id": file_id, "format": fmt, "size": len(cleaned), "sha256": digest, "orientation": orientation}


def _store(root, digest, data):
    """Keep ``data`` under its own sha256 name. A file already there is kept only when its content still matches;
    a truncated or damaged one is replaced. The new content is written beside it and moved in whole, so two adds
    of the same content never collide and a reader never sees half a file."""
    path = root / digest
    try:
        read_verified(root, digest, len(data))
        return
    except ValueError:
        pass
    fd, temporary = tempfile.mkstemp(dir=root, prefix=f".{digest}.")  # created 0600
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def add(db, values, content, *, actor, allowed=None):
    """Register a patient photo or document; metadata is stripped outside the write lock, bytes inside it.

    ``allowed`` is the launch scope: a restricted launch adds files only to its own patients (#1206)."""
    prepared = _prepare_add(db, values, content, actor=actor, allowed=allowed)
    with transaction(db):
        # The room may have been unlinked or put on hold while the content was cleaned.
        homecare_links.require_patient_scope(db, prepared[0], allowed)
        return add_tx(db, values, content, actor=actor, _prepared=prepared)


def of_patient(db, patient_id, *, include_withdrawn=False):
    """The patient's file rows, newest first; never the content."""
    sql = ("SELECT file_id,patient_id,kind,title,taken_on,format,size,sha256,orientation,added_by,added_at,"
           "withdrawn_by,withdrawn_at,replaces FROM patient_files WHERE patient_id=?")
    if not include_withdrawn:
        sql += " AND withdrawn_at IS NULL"
    return [dict(row) for row in db.execute(sql + " ORDER BY file_id DESC", (patient_id,)).fetchall()]


def _file_action(db, file_id, action):
    row = db.execute("SELECT * FROM patient_files WHERE file_id=?", (file_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    state = "withdrawn" if row["withdrawn_at"] is not None else "active"
    return row, homecare_states.require_record_action("core.file", state, action)


def withdraw_tx(db, file_id, *, actor):
    """The checked withdrawal inside a caller's transaction; the row stays, the screen drops it."""
    if not db.in_transaction:
        raise RuntimeError("file write outside transaction")
    require_actor(db, actor)
    if not positive(file_id):
        raise InvalidFields(["file_id"])
    row, event = _file_action(db, file_id, "file.withdraw")
    db.execute("UPDATE patient_files SET withdrawn_by=?, withdrawn_at=? WHERE file_id=?",
               (actor, time.time(), file_id))
    audit(db, actor, event, file_id, dict(row), None)
    return {"file_id": file_id}


def withdraw(db, file_id, *, actor):
    """Withdraw one file: hidden everywhere, the record stays."""
    with transaction(db):
        return withdraw_tx(db, file_id, actor=actor)


def serve(db, file_id, *, actor, allowed=None):
    """``(row, bytes)`` of one file with its view recorded; content is read and verified outside the write lock."""
    require_actor(db, actor)
    row, _ = _file_action(db, file_id, "file.view")
    homecare_links.require_patient_scope(db, row["patient_id"], allowed)
    content = read_verified(root_for(db), row["sha256"], row["size"])
    with transaction(db):
        # The room may have been unlinked or put on hold during the disk read.
        homecare_links.require_patient_scope(db, row["patient_id"], allowed)
        return serve_tx(db, file_id, actor=actor, _content=content)


def serve_tx(db, file_id, *, actor, _content=None):
    """``(row, bytes)`` of one file with its view recorded; when the record cannot be written, nothing is served."""
    if not db.in_transaction:
        raise RuntimeError("file read outside transaction")
    require_actor(db, actor)
    row, event = _file_action(db, file_id, "file.view")
    content = read_verified(root_for(db), row["sha256"], row["size"]) if _content is None else _content
    audit(db, actor, event, file_id, None, {"patient_id": row["patient_id"]})
    return dict(row), content


_TEMP_SUFFIXES = (".tmp", ".part", ".partial")


def _is_temp_entry(name: str) -> bool:
    return name.startswith(".") or name.endswith(_TEMP_SUFFIXES)


def check(db, root):
    """Ledger/content mismatches: rows without content, content without rows, size mismatches — counts only."""
    live = {row["sha256"]: row["size"] for row in db.execute(
        "SELECT sha256,size FROM patient_files WHERE withdrawn_at IS NULL").fetchall()}
    known = {row["sha256"] for row in db.execute("SELECT sha256 FROM patient_files").fetchall()}
    missing = 0
    wrong = 0
    for digest, size in live.items():
        path = Path(root) / digest
        if not path.is_file():
            missing += 1
        elif path.stat().st_size != size:
            wrong += 1
    orphans = 0
    if Path(root).is_dir():
        for entry in os.listdir(root):
            if _is_temp_entry(entry):
                continue
            if entry not in known:
                orphans += 1
    return {"missing_content": missing, "size_mismatch": wrong, "orphan_content": orphans}


def enough_free(root, needed, *, floor_mb=None):
    """Whether ``root``'s device holds ``needed`` bytes plus the floor; uploads stop before saving when not."""
    import shutil
    floor = (floor_mb if floor_mb is not None else 500) * 1024 * 1024
    try:
        return shutil.disk_usage(root).free >= needed + floor
    except OSError:
        return False


def prune_withdrawn(db, root, *, days=None, now=None):
    """Delete the content of rows withdrawn longer than ``days`` ago, unless a live row names the same content.

    The ledger rows stay; only the bytes go.  Links are never followed: a planted symlink in the store
    removes itself, not its target.  ``days`` defaults to the output-retention setting (30 unset);
    a read failure or corrupt value raises instead of falling back to that default, so a longer
    configured retention is never silently shortened into early deletion.
    The rows are read and the content unlinked inside the write lock, so a registration of the same
    content in progress either commits first (and its row protects the file) or stores the bytes again
    afterwards.  A read-only connection cannot take the write lock — SQLite never contends for one it
    cannot use — so the lock and the re-read go through a short read-write connection that writes nothing.
    """
    row = db.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()
    if row is None or not row["file"]:
        raise RuntimeError("homecare database without a file")
    removed = 0
    lockdb = connect_store(row["file"], (), migrate=False)
    try:
        with transaction(lockdb):
            # A longer retention may have committed while this cleanup waited for the writer.
            if days is None:
                days = homecare_settings.stored_value(
                    lockdb, homecare_settings.CORE_SCHEMA, "core.security.output_retention_days")
                if days is None:
                    raise ValueError("invalid output_retention_days")
            now = time.time() if now is None else now
            cutoff = now - days * 86400
            rows = lockdb.execute(
                "SELECT sha256 FROM patient_files WHERE withdrawn_at IS NOT NULL AND withdrawn_at<?", (cutoff,)).fetchall()
            live = {found["sha256"] for found in lockdb.execute(
                "SELECT sha256 FROM patient_files WHERE withdrawn_at IS NULL").fetchall()}
            try:
                dir_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except FileNotFoundError:
                # The first upload creates the store. A missing store with live references is still a fault.
                if live:
                    raise
                return 0
            try:
                for found in rows:
                    digest = found["sha256"]
                    if digest in live or "/" in digest or digest in (".", ".."):
                        continue
                    try:
                        os.unlink(digest, dir_fd=dir_fd)
                        removed += 1
                    except FileNotFoundError:
                        pass
            finally:
                os.close(dir_fd)
    finally:
        lockdb.close()
    return removed
