"""Patient files: metadata stripping, format validation by leading bytes, withdrawal, view recording."""
import json
import sqlite3
import threading
import time

import pytest

import homecare_catalog
import homecare_files as files
import homecare_records as records
import homecare_store
from homecare_store import transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = time.strftime("%Y-%m-%d", time.localtime())


def _setup(db):
    actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]
    return actor, patient


def _jpeg(*, exif=True, comment=True, trailing=True, orientation=6):
    """A minimal synthetic JPEG: SOI, APP0, optional Exif APP1, optional COM, SOS, entropy, EOI, garbage."""
    out = bytearray(b"\xff\xd8")
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    out += app0
    if exif:
        # little-endian TIFF, IFD0 at offset 8, one entry: tag 0x0112 SHORT = orientation
        tiff = b"II" + (42).to_bytes(2, "little") + (8).to_bytes(4, "little")
        tiff += (1).to_bytes(2, "little")
        tiff += (0x0112).to_bytes(2, "little") + (3).to_bytes(2, "little") + (1).to_bytes(4, "little")
        tiff += orientation.to_bytes(2, "little") + b"\x00\x00"
        tiff += (0).to_bytes(4, "little")
        payload = b"Exif\x00\x00" + tiff
        out += b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    if comment:
        payload = b"secret comment"
        out += b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    out += b"\x11\x22\x33\xff\x00\x44"  # entropy bytes with a stuffed FF
    out += b"\xff\xd9"
    if trailing:
        out += b"TRAILINGGARBAGE"
    return bytes(out)


def _png(*, text=True, trailing=True):
    out = bytearray(b"\x89PNG\r\n\x1a\n")

    def chunk(kind, payload):
        return len(payload).to_bytes(4, "big") + kind + payload + b"\x00\x00\x00\x00"

    out += chunk(b"IHDR", b"\x00" * 13)
    if text:
        out += chunk(b"tEXt", b"Comment\x00secret")
        out += chunk(b"eXIf", b"exif-bytes")
        out += chunk(b"tIME", b"\x07\xe8\x01\x01\x00\x00\x00")
    out += chunk(b"IDAT", b"\x78\x9c")
    out += chunk(b"IEND", b"")
    if trailing:
        out += b"GARBAGE"
    return bytes(out)


def test_jpeg_is_stripped_of_exif_comments_and_trailing_garbage(db):
    actor, patient = _setup(db)
    original = _jpeg()
    written = files.add(db, {"patient_id": patient, "kind": "directions", "title": "玄関"}, original, actor=actor)
    assert written["format"] == "jpeg" and written["orientation"] == 6
    stored = (files.root_for(db) / written["sha256"]).read_bytes()
    assert b"secret comment" not in stored and b"TRAILINGGARBAGE" not in stored
    assert b"Exif" not in stored
    assert stored.startswith(b"\xff\xd8") and stored.endswith(b"\xff\xd9")
    assert b"JFIF" in stored  # APP0 stays


def test_jpeg_concatenated_images_are_dropped_at_the_first_eoi(db):
    actor, patient = _setup(db)
    second = bytearray(b"\xff\xd8")
    payload = b"Exif\x00\x00" + b"SECONDIMAGELOCATION"
    second += b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    second += b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    second += b"\x99\x88\x77"
    second += b"\xff\xd9"
    paired = files.add(db, {"patient_id": patient, "kind": "directions", "title": "連結"},
                       _jpeg(trailing=False) + bytes(second), actor=actor)
    single = files.add(db, {"patient_id": patient, "kind": "directions", "title": "単独"},
                       _jpeg(), actor=actor)
    root = files.root_for(db)
    stored = (root / paired["sha256"]).read_bytes()
    assert b"SECONDIMAGELOCATION" not in stored
    assert stored.endswith(b"\xff\xd9")
    # the first image alone strips to the same bytes, so the digests agree
    assert stored == (root / single["sha256"]).read_bytes()


def test_jpeg_entropy_restart_markers_and_stuffed_bytes_are_kept(db):
    actor, patient = _setup(db)
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    out += b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    entropy = b"\x11\xff\xd0\x22\xff\xd7\x33\xff\x00\x44"  # restart markers and a stuffed FF
    out += entropy + b"\xff\xd9"
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "連写"}, bytes(out), actor=actor)
    stored = (files.root_for(db) / written["sha256"]).read_bytes()
    assert entropy in stored and stored.endswith(b"\xff\xd9")


def test_jpeg_fill_bytes_before_eoi_and_restart_markers_are_accepted(db):
    actor, patient = _setup(db)
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    out += b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    out += b"\x11\x22\xff\xff\xd0\x33"  # a padded restart marker inside the entropy data
    out += b"\x44\xff\xff\xff\xd9"  # fill bytes before the EOI marker
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "充填"}, bytes(out), actor=actor)
    stored = (files.root_for(db) / written["sha256"]).read_bytes()
    assert stored.endswith(b"\xff\xff\xff\xd9") and b"\x11\x22" in stored


def test_jpeg_a_second_scan_segment_of_the_same_image_is_kept(db):
    actor, patient = _setup(db)
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    out += b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    out += b"\x11\x22"  # first scan's entropy ends at the next structural marker
    out += b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    out += b"\x33\x44\xff\xd9"
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "段階"}, bytes(out), actor=actor)
    stored = (files.root_for(db) / written["sha256"]).read_bytes()
    assert b"\x11\x22" in stored and b"\x33\x44" in stored
    assert stored.count(b"\xff\xda") == 2 and stored.endswith(b"\xff\xd9")


def test_png_is_stripped_of_text_chunks_and_trailing_garbage(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "駐車位置"}, _png(), actor=actor)
    stored = (files.root_for(db) / written["sha256"]).read_bytes()
    assert b"tEXt" not in stored and b"eXIf" not in stored and b"tIME" not in stored
    assert b"GARBAGE" not in stored
    assert b"IHDR" in stored and stored.endswith(b"IEND\x00\x00\x00\x00")


def test_format_is_decided_by_leading_bytes_not_the_name(db):
    actor, patient = _setup(db)
    with pytest.raises(ValueError, match="bad_format"):
        files.add(db, {"patient_id": patient, "kind": "other", "title": "偽装"}, b"not an image at all", actor=actor)
    with pytest.raises(ValueError, match="bad_format"):
        files.add(db, {"patient_id": patient, "kind": "other", "title": "切断"}, b"\xff\xd8\xff\xe0\x00", actor=actor)
    # a pdf outside the document kind is refused: its embedded information cannot be stripped
    with pytest.raises(ValueError, match="pdf_document_only"):
        files.add(db, {"patient_id": patient, "kind": "directions", "title": "指示書"}, b"%PDF-1.4 fake", actor=actor)
    written = files.add(db, {"patient_id": patient, "kind": "document", "title": "指示書"}, b"%PDF-1.4 fake", actor=actor)
    assert written["format"] == "pdf"


def test_size_and_count_limits(db):
    actor, patient = _setup(db)
    big = b"\xff\xd8" + b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + \
        b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x00" * (files.MAX_SIZE) + b"\xff\xd9"
    with pytest.raises(ValueError, match="file_too_large"):
        files.add(db, {"patient_id": patient, "kind": "other", "title": "大きすぎ"}, big, actor=actor)
    for n in range(files.MAX_PER_PATIENT):
        files.add(db, {"patient_id": patient, "kind": "other", "title": f"写真{n}"},
                  _jpeg(comment=False, trailing=False), actor=actor)
    # identical content collapses to one stored file, but the row count still caps
    with pytest.raises(ValueError, match="too_many_files"):
        files.add(db, {"patient_id": patient, "kind": "other", "title": "超過"}, _jpeg(), actor=actor)


def test_withdrawal_hides_the_file_and_the_row_stays(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    assert len(files.of_patient(db, patient)) == 1
    files.withdraw(db, written["file_id"], actor=actor)
    assert files.of_patient(db, patient) == []
    assert len(files.of_patient(db, patient, include_withdrawn=True)) == 1
    with pytest.raises(ValueError, match="not_found"):
        files.withdraw(db, written["file_id"], actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        with transaction(db):
            files.serve_tx(db, written["file_id"], actor=actor)


def test_serving_records_the_view(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    with transaction(db):
        row, content = files.serve_tx(db, written["file_id"], actor=actor)
    assert content.startswith(b"\xff\xd8") and row["orientation"] == 6
    views = db.execute("SELECT * FROM audit_events WHERE kind='file.view' AND entity_id=?",
                       (written["file_id"],)).fetchall()
    assert len(views) == 1 and views[0]["actor_staff_id"] == actor


def test_check_counts_the_three_mismatches(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    assert files.check(db, root) == {"missing_content": 0, "size_mismatch": 0, "orphan_content": 0}
    (root / written["sha256"]).unlink()
    (root / ("0" * 64)).write_bytes(b"orphan")
    out = files.check(db, root)
    assert out["missing_content"] == 1 and out["orphan_content"] == 1


def test_api_routes_list_serve_and_withdraw(db):
    import homecare_api
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "directions", "title": "玄関"}, _jpeg(), actor=actor)
    listed = homecare_api.read(db, "files", {"patient": str(patient)}, registry=REGISTRY, mcs_patients=[])
    assert [row["file_id"] for row in listed["items"]] == [written["file_id"]]
    served = homecare_api.read(db, "file", {"id": str(written["file_id"]), "actor": str(actor)},
                               registry=REGISTRY, mcs_patients=[])
    assert served.mime == "image/jpeg" and served.data.startswith(b"\xff\xd8")
    views = db.execute("SELECT count(*) AS n FROM audit_events WHERE kind='file.view'").fetchone()["n"]
    assert views == 1
    homecare_api.write(db, "file.withdraw", {"actor": actor, "id": written["file_id"]},
                       registry=REGISTRY, allowed=None, mcs_patients=[])
    with pytest.raises(ValueError, match="not_found"):
        homecare_api.read(db, "file", {"id": str(written["file_id"]), "actor": str(actor)},
                          registry=REGISTRY, mcs_patients=[])


def test_prune_before_first_upload_needs_no_directory(db):
    root = files.root_for(db)
    assert not root.exists()
    assert files.prune_withdrawn(db, root) == 0
    assert not root.exists()


def test_prune_does_not_ignore_a_missing_store_with_live_files(db, tmp_path):
    actor, patient = _setup(db)
    files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    root.rename(tmp_path / "moved")
    with pytest.raises(FileNotFoundError):
        files.prune_withdrawn(db, root)


def test_prune_refuses_a_symlinked_store(db, tmp_path):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    files.withdraw(db, written["file_id"], actor=actor)
    root = files.root_for(db)
    outside = tmp_path / "outside"
    root.rename(outside)
    root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        files.prune_withdrawn(db, root, days=30, now=time.time() + 31 * 86400)
    assert (outside / written["sha256"]).is_file()


def test_prune_withdrawn_removes_old_content_but_keeps_live_references(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    files.withdraw(db, written["file_id"], actor=actor)
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 31 * 86400, written["file_id"]))
    # same content re-registered and still live: never pruned
    again = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関2"}, _jpeg(), actor=actor)
    assert files.prune_withdrawn(db, root, days=30) == 0
    assert (root / written["sha256"]).exists()
    files.withdraw(db, again["file_id"], actor=actor)
    assert files.prune_withdrawn(db, root, days=30) == 1
    assert not (root / written["sha256"]).exists()
    # the rows themselves stay
    assert len(files.of_patient(db, patient, include_withdrawn=True)) == 2


@pytest.mark.parametrize("saved", ["false", "49", "102401", '"500"', "1.5", "not-json", "1e400"])
def test_invalid_disk_floor_cannot_lower_the_upload_guard(db, saved):
    actor, patient = _setup(db)
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.security.upload_free_floor_mb','core',?,?,?,?)", (saved, actor, 1, 1))
    with pytest.raises(ValueError, match="upload_floor_invalid"):
        files.add(db, {"patient_id": patient, "kind": "other", "title": "合成"}, _jpeg(), actor=actor)
    assert not files.root_for(db).exists()
    assert not db.execute("SELECT 1 FROM patient_files").fetchone()


def _retention_setting(db, value_json, actor):
    now = time.time()
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.security.output_retention_days','core',?,?,?,?)",
               (value_json, actor, now, now))


def test_prune_honors_a_longer_configured_retention(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    files.withdraw(db, written["file_id"], actor=actor)
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 31 * 86400, written["file_id"]))
    _retention_setting(db, "90", actor)
    # withdrawn 31 days ago but retention is 90: content stays
    assert files.prune_withdrawn(db, root) == 0
    assert (root / written["sha256"]).exists()
    # once past the configured retention it goes
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 91 * 86400, written["file_id"]))
    assert files.prune_withdrawn(db, root) == 1
    assert not (root / written["sha256"]).exists()


@pytest.mark.parametrize("bad_value", ["not-json{", "false", "true", "0", "-5", "3651", "\"90\"", "null"])
def test_prune_aborts_on_a_corrupt_retention_setting_without_deleting(db, bad_value):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    files.withdraw(db, written["file_id"], actor=actor)
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 31 * 86400, written["file_id"]))
    _retention_setting(db, bad_value, actor)
    with pytest.raises((ValueError, TypeError)):
        files.prune_withdrawn(db, root)
    assert (root / written["sha256"]).exists()


def test_prune_aborts_when_the_retention_setting_read_fails(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    files.withdraw(db, written["file_id"], actor=actor)
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 31 * 86400, written["file_id"]))
    db.execute("DROP TABLE homecare_settings")
    with pytest.raises(sqlite3.Error):
        files.prune_withdrawn(db, root)
    assert (root / written["sha256"]).exists()


def test_prune_never_unlinks_content_while_the_same_content_is_registering(db, tmp_path):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    files.withdraw(db, written["file_id"], actor=actor)
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 31 * 86400, written["file_id"]))
    db_path = db.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()["file"]
    started = threading.Event()
    release = threading.Event()
    outcome = {}

    def register():
        try:
            writer = homecare_store.connect(db_path, REGISTRY.modules)
            try:
                writer.execute("BEGIN IMMEDIATE")
                files.add_tx(writer, {"patient_id": patient, "kind": "other", "title": "再登録"}, _jpeg(), actor=actor)
                started.set()
                release.wait(10)
                writer.execute("COMMIT")
            finally:
                writer.close()
        except BaseException as exc:  # surfaced in the main thread
            outcome["register_error"] = exc

    def prune():
        try:
            readonly = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            readonly.row_factory = sqlite3.Row
            try:
                outcome["removed"] = files.prune_withdrawn(readonly, root, days=30)
            finally:
                readonly.close()
        except BaseException as exc:
            outcome["prune_error"] = exc

    try:
        adding = threading.Thread(target=register)
        adding.start()
        assert started.wait(10)
        pruning = threading.Thread(target=prune)
        pruning.start()
        time.sleep(0.5)  # pruning must be waiting for the registration's write lock, not deleting
        release.set()
        adding.join(10)
        pruning.join(10)
    finally:
        release.set()
    assert not outcome.get("register_error") and not outcome.get("prune_error")
    assert outcome["removed"] == 0
    assert (root / written["sha256"]).exists()
    live = db.execute("SELECT count(*) AS n FROM patient_files WHERE withdrawn_at IS NULL").fetchone()["n"]
    assert live == 1


def test_prune_withdrawn_never_follows_a_planted_symlink(db, tmp_path):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    files.withdraw(db, written["file_id"], actor=actor)
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (time.time() - 31 * 86400, written["file_id"]))
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me")
    link = root / written["sha256"]
    link.unlink()
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    files.prune_withdrawn(db, root, days=30)
    assert outside.read_text() == "keep me" and not link.exists()


def test_upload_stops_when_the_disk_is_below_the_floor(db, monkeypatch):
    actor, patient = _setup(db)
    monkeypatch.setattr(files, "enough_free", lambda root, needed, **kw: False)
    with pytest.raises(ValueError, match="disk_full"):
        files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)


def test_a_damaged_stored_copy_is_rewritten_and_no_temporary_file_is_left(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    stored = (root / written["sha256"]).read_bytes()
    (root / written["sha256"]).write_bytes(stored[:10])  # 途中で切れた保存
    again = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関2"}, _jpeg(), actor=actor)
    assert again["sha256"] == written["sha256"]
    assert (root / written["sha256"]).read_bytes() == stored
    assert sorted(p.name for p in root.iterdir()) == [written["sha256"]]
    assert files.check(db, root) == {"missing_content": 0, "size_mismatch": 0, "orphan_content": 0}


def test_taken_on_must_be_a_real_day(db):
    actor, patient = _setup(db)
    with pytest.raises(records.InvalidFields) as error:
        files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関", "taken_on": "2026-99-99"}, _jpeg(),
                  actor=actor)
    assert error.value.fields == ["taken_on"]


def test_serving_rejects_damaged_bytes_and_links_without_logging_a_view(db):
    actor, patient = _setup(db)
    values = {"patient_id": patient, "kind": "other", "title": "合成"}
    written = files.add(db, values, _jpeg(), actor=actor)
    path = files.root_for(db) / written["sha256"]
    original = path.read_bytes()
    path.write_bytes(b"x" * len(original))
    with pytest.raises(ValueError, match="file_missing"), transaction(db):
        files.serve_tx(db, written["file_id"], actor=actor)
    path.unlink()
    other = path.parent.parent / "other"
    other.write_bytes(original)
    path.symlink_to(other)
    with pytest.raises(ValueError, match="file_missing"), transaction(db):
        files.serve_tx(db, written["file_id"], actor=actor)
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='file.view'").fetchone()[0] == 0
    files.add(db, values, _jpeg(), actor=actor)
    assert not path.is_symlink() and path.read_bytes() == original


def test_add_checks_and_stores_inside_the_write_transaction_and_serve_reads_outside(db, monkeypatch):
    actor, patient = _setup(db)
    states = {}
    real_enough_free = files.enough_free
    real_store = files._store
    real_read = files.read_verified

    def tracked_enough_free(root, needed, **kw):
        states["free_in_tx"] = db.in_transaction
        return real_enough_free(root, needed, **kw)

    def tracked_store(root, digest, data):
        states["store_in_tx"] = db.in_transaction
        return real_store(root, digest, data)

    def tracked_read(root, digest, size):
        states["read_in_tx"] = db.in_transaction
        return real_read(root, digest, size)

    monkeypatch.setattr(files, "enough_free", tracked_enough_free)
    monkeypatch.setattr(files, "_store", tracked_store)
    monkeypatch.setattr(files, "read_verified", tracked_read)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    row, content = files.serve(db, written["file_id"], actor=actor)
    assert states["free_in_tx"] is True
    assert states["store_in_tx"] is True
    assert states["read_in_tx"] is False
    assert row["file_id"] == written["file_id"] and content.startswith(b"\xff\xd8")
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='file.view'").fetchone()[0] == 1


def test_check_ignores_temporary_and_hidden_files(db):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "玄関"}, _jpeg(), actor=actor)
    root = files.root_for(db)
    (root / f".{written['sha256']}.abc123").write_bytes(b"in-flight")
    (root / "partial.tmp").write_bytes(b"temp")
    (root / "partial.part").write_bytes(b"part")
    assert files.check(db, root) == {"missing_content": 0, "size_mismatch": 0, "orphan_content": 0}


def test_prune_reads_retention_after_acquiring_the_writer(db, monkeypatch):
    actor, patient = _setup(db)
    written = files.add(db, {"patient_id": patient, "kind": "other", "title": "合成"}, _jpeg(), actor=actor)
    files.withdraw(db, written["file_id"], actor=actor)
    now = time.time()
    db.execute("UPDATE patient_files SET withdrawn_at=? WHERE file_id=?", (now - 31 * 86400, written["file_id"]))
    root = files.root_for(db)
    original = files.connect_store

    def extend_retention(*args, **kwargs):
        _retention_setting(db, "90", actor)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(files, "connect_store", extend_retention)
        assert files.prune_withdrawn(db, root, now=now) == 0
    assert (root / written["sha256"]).exists()
    assert files.prune_withdrawn(db, root, now=now + 60 * 86400) == 1


def _jpeg_variant(tag):
    """Two uploads must differ in content or the same hash row test is meaningless."""
    return _jpeg()[:-len(b"TRAILINGGARBAGE")] + tag + b"TRAILINGGARBAGE"


def test_reregistered_file_is_linked_to_the_version_it_replaces(db):
    actor, patient = _setup(db)
    first = files.add(db, {"patient_id": patient, "kind": "document", "title": "指示書"},
                      _jpeg_variant(b"ONE-----"), actor=actor)
    second = files.add(db, {"patient_id": patient, "kind": "document", "title": "指示書（再発行）",
                            "replaces": first["file_id"]}, _jpeg_variant(b"TWO-----"), actor=actor)
    rows = {row["file_id"]: row for row in files.of_patient(db, patient)}
    assert rows[second["file_id"]]["replaces"] == first["file_id"]
    assert rows[first["file_id"]]["replaces"] is None
    # The original stays registered and openable: replacing never withdraws it.
    assert rows[first["file_id"]]["withdrawn_at"] is None
    audits = db.execute(
        "SELECT after_json FROM audit_events WHERE kind='file.add' AND entity_id=?",
        (second["file_id"],)).fetchall()
    assert json.loads(audits[0][0])["replaces"] == first["file_id"]


def test_replaces_must_reference_an_active_file_of_the_same_patient(db):
    actor, patient = _setup(db)
    other_patient = records.create(db, "patient", {"name": "合成 太郎", "phone": "111"},
                                   actor=actor, registry=REGISTRY)["patient_id"]
    foreign = files.add(db, {"patient_id": other_patient, "kind": "document", "title": "別の患者"},
                        _jpeg_variant(b"FOREIGN-"), actor=actor)
    own = files.add(db, {"patient_id": patient, "kind": "document", "title": "指示書"},
                    _jpeg_variant(b"OWN-----"), actor=actor)
    files.withdraw(db, own["file_id"], actor=actor)
    bad_values = [
        {"patient_id": patient, "kind": "document", "title": "差替え", "replaces": foreign["file_id"]},
        {"patient_id": patient, "kind": "document", "title": "差替え", "replaces": 999999},
        {"patient_id": patient, "kind": "document", "title": "差替え", "replaces": "12"},
    ]
    for values in bad_values:
        with pytest.raises(files.InvalidFields):
            files.add(db, values, _jpeg_variant(b"REJECT--"), actor=actor)
    with pytest.raises(ValueError, match="replaces_withdrawn"):
        files.add(db, {"patient_id": patient, "kind": "document", "title": "差替え",
                       "replaces": own["file_id"]}, _jpeg_variant(b"REJECT--"), actor=actor)
    # Nothing was written by the rejected attempts.
    assert db.execute(
        "SELECT count(*) FROM patient_files WHERE patient_id=? AND title='差替え'", (patient,)).fetchone()[0] == 0


def test_replacement_can_chain_across_versions(db):
    actor, patient = _setup(db)
    versions = []
    previous = None
    for tag, title in ((b"V1-------", "指示書"), (b"V2-------", "指示書 第2版"), (b"V3-------", "指示書 第3版")):
        values = {"patient_id": patient, "kind": "document", "title": title}
        if previous is not None:
            values["replaces"] = previous
        written = files.add(db, values, _jpeg_variant(tag), actor=actor)
        versions.append(written["file_id"])
        previous = written["file_id"]
    rows = {row["file_id"]: row for row in files.of_patient(db, patient)}
    assert rows[versions[1]]["replaces"] == versions[0]
    assert rows[versions[2]]["replaces"] == versions[1]
