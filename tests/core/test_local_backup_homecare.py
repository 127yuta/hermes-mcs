"""Local backups of the home-care records database: daily, pre-update, list/verify and plain restore — synthetic files only."""
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path, PurePath
from unittest.mock import patch

import pytest

import backup_names
import homecare_catalog
import homecare_store
import local_backup
import mcs_local_backup

MODULES = homecare_catalog.registry(["pharmacy"]).modules


@pytest.fixture
def world(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    backups = data / "backups"
    homecare = data / "homecare.db"
    monkeypatch.setattr(local_backup, "BACKUP_DIR", str(backups))
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(homecare))
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(data / "homecare_files"))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(backups / "homecare_files"))
    usage = local_backup.shutil.disk_usage(tmp_path)
    monkeypatch.setattr(local_backup.shutil, "disk_usage",
                        lambda _: type(usage)(usage.total, usage.used, 16 * 1024**3))
    parent = tmp_path / "restore-parent"
    parent.mkdir(mode=0o700)
    return homecare, backups, parent


def _records(path, note):
    """A WAL home-care database whose last write is still only in the -wal file."""
    db = homecare_store.connect(path, MODULES)
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE IF NOT EXISTS synthetic_note(text TEXT)")
    db.execute("INSERT INTO synthetic_note VALUES (?)", (note,))
    return db


def _notes(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return [row[0] for row in db.execute("SELECT text FROM synthetic_note")]
    finally:
        db.close()


def _stamp(monkeypatch, value):
    monkeypatch.setattr(local_backup.time, "strftime", lambda fmt: value if "-" not in fmt else value + "-000000")


def test_absent_records_database_is_neither_created_nor_backed_up(world):
    homecare, backups, _ = world
    assert local_backup.daily_homecare_backup() is None
    assert local_backup.preupdate_homecare_backup() is None
    assert not homecare.exists() and not backups.exists()


def test_daily_copy_includes_wal_writes_and_rotates_only_its_own_files(world, monkeypatch):
    homecare, backups, _ = world
    live = _records(homecare, "合成メモ")
    try:
        assert (homecare.parent / "homecare.db-wal").stat().st_size > 0
        for day in ("20261101", "20261102", "20261103", "20261104"):
            _stamp(monkeypatch, day)
            assert local_backup.daily_homecare_backup() is None
        backups.joinpath("ledger-20261101.db").write_bytes(b"synthetic ledger")
        _stamp(monkeypatch, "20261105")
        assert local_backup.daily_homecare_backup() is None
    finally:
        live.close()
    names = sorted(os.listdir(backups))
    # rotation keeps the newest three days; older retained copies are compressed
    assert [n for n in names if n.startswith("homecare-") and n.endswith((".db", ".db.xz"))] == [
        "homecare-20261103.db.xz", "homecare-20261104.db.xz", "homecare-20261105.db"]
    assert "ledger-20261101.db" in names and "homecare-20261105.db.ok" in names
    assert _notes(backups / "homecare-20261105.db") == ["合成メモ"]
    assert oct(os.stat(backups / "homecare-20261105.db").st_mode & 0o777) == "0o600"


def _orphan(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("INSERT INTO care_team(patient_id, staff_id, role, started_at, started_by) "
                   "VALUES(999, 888, 'pharmacy.x', 1, 888)")
        db.commit()


def _legacy_marker(path):
    st = path.stat()
    path.with_suffix(".db.ok").write_text(f"{st.st_size} {st.st_mtime_ns}")


def test_broken_references_never_replace_or_rotate_a_restorable_backup(world, monkeypatch):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    _stamp(monkeypatch, "20261101")
    local_backup.daily_homecare_backup()
    good = backups / "homecare-20261101.db"
    _orphan(homecare)
    for day in ("20261102", "20261103", "20261104"):
        _stamp(monkeypatch, day)
        with pytest.raises(local_backup.MaintenanceError, match="backup_verify_failed"):
            local_backup.daily_homecare_backup()
    with pytest.raises(local_backup.MaintenanceError, match="backup_verify_failed"):
        local_backup.preupdate_homecare_backup()
    assert list(backups.glob("*.db")) == [good]
    target = parent / "data"
    mcs_local_backup.restore(good.name, destination=str(target))
    assert _notes(target / "homecare.db") == ["合成"]


def test_old_daily_marker_requires_current_verification_before_reuse(world, monkeypatch):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    _stamp(monkeypatch, "20261101")
    local_backup.daily_homecare_backup()
    today = backups / "homecare-20261101.db"
    _orphan(today)
    _legacy_marker(today)
    [old] = mcs_local_backup.list_backups(verify=True)
    assert (old["marker"], old["check"]) == ("unverified", "backup_integrity_failed")

    local_backup.daily_homecare_backup()
    [fixed] = mcs_local_backup.list_backups(verify=True)
    assert (fixed["marker"], fixed["check"]) == ("verified", "ok")
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("reopened verified backup"))
    assert local_backup.daily_homecare_backup() is None


def test_intact_legacy_copy_is_revalidated_in_place(world, monkeypatch):
    homecare, backups, _ = world
    _records(homecare, "合成 A").close()
    _stamp(monkeypatch, "20261101")
    local_backup.daily_homecare_backup()
    today = backups / "homecare-20261101.db"
    _legacy_marker(today)
    _records(homecare, "合成 B").close()
    local_backup.daily_homecare_backup()
    assert _notes(today) == ["合成 A"]
    [row] = mcs_local_backup.list_backups(verify=True)
    assert (row["marker"], row["check"]) == ("verified", "ok")


def test_rotation_waits_for_three_current_markers_before_pruning_older_copies(world, monkeypatch):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    _stamp(monkeypatch, "20261101")
    local_backup.daily_homecare_backup()
    good = backups / "homecare-20261101.db"
    for day in ("20261102", "20261103"):
        legacy = backups / f"homecare-{day}.db"
        shutil.copyfile(good, legacy)
        _orphan(legacy)
        _legacy_marker(legacy)
    for day in ("20261104", "20261105"):
        _stamp(monkeypatch, day)
        local_backup.daily_homecare_backup()
        # compression rewrites the verified copy in place but never drops the generation
        assert good.is_file() or backups.joinpath(good.name + ".xz").is_file()
    _stamp(monkeypatch, "20261106")
    local_backup.daily_homecare_backup()
    assert {p.name for p in backups.glob("*.db*") if p.name.endswith((".db", ".db.xz"))} == {
        "homecare-20261104.db.xz", "homecare-20261105.db.xz", "homecare-20261106.db"}


def test_a_file_that_is_not_home_care_records_is_refused(world):
    homecare, backups, _ = world
    other = sqlite3.connect(homecare)
    other.execute("CREATE TABLE unrelated(x)")
    other.commit()
    other.close()
    with pytest.raises(local_backup.MaintenanceError, match="backup_verify_failed"):
        local_backup.daily_homecare_backup()
    assert not [n for n in os.listdir(backups) if n.startswith("homecare-")]


def test_preupdate_copies_keep_the_newest_three(world, monkeypatch):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    paths = []
    for second in range(4):
        monkeypatch.setattr(local_backup.time, "strftime", lambda _f, s=second: f"20261101-00000{s}")
        paths.append(local_backup.preupdate_homecare_backup())
    assert len([n for n in os.listdir(backups) if n.endswith(".db")]) == 4   # rotation is separate
    local_backup.rotate_homecare_preupdate()
    kept = sorted(n for n in os.listdir(backups) if n.endswith(".db"))
    assert kept == sorted(os.path.basename(p) for p in paths[1:])
    assert {backup_names.backup_class(n) for n in kept} == {"homecare_preupdate"}


def test_a_hand_named_preupdate_copy_is_never_rotated(world, monkeypatch):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    backups.mkdir(mode=0o700)
    hand = backups / "homecare-preupdate-1.2.2.db"
    hand.write_bytes(b"synthetic hand copy")
    for second in range(4):
        monkeypatch.setattr(local_backup.time, "strftime", lambda _f, s=second: f"20261101-00000{s}")
        local_backup.preupdate_homecare_backup()
    local_backup.rotate_homecare_preupdate()
    assert hand.exists() and backup_names.backup_class(hand.name) == "manual"


def test_a_failed_attempt_discards_only_its_own_copy(world, monkeypatch):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    monkeypatch.setattr(local_backup.time, "strftime", lambda _f: "20261101-000000")
    kept = local_backup.preupdate_homecare_backup()
    monkeypatch.setattr(local_backup.time, "strftime", lambda _f: "20261102-000000")
    failed = local_backup.preupdate_homecare_backup()
    local_backup.discard_homecare_preupdate(failed)
    local_backup.discard_homecare_preupdate(str(homecare))      # never a non-copy
    assert os.path.exists(kept) and not os.path.exists(failed) and homecare.exists()


def test_home_care_copies_are_not_ledger_restore_points():
    assert backup_names.backup_class("homecare-20261101.db") == "homecare_daily"
    assert backup_names.backup_class("homecare-20261101.db.ok") == "homecare_daily_ok"
    assert backup_names.backup_class("homecare-preupdate-20261101-000000-x.db") == "homecare_preupdate"
    assert backup_names.backup_class("homecare-rollback-20261101-000000-x.db") == "homecare_rollback"
    assert not backup_names.restorable("homecare-20261101.db")
    assert not backup_names.restorable("homecare-rollback-20261101-000000-x.db")
    assert not backup_names.restorable("homecare-preupdate-20261101-000000-x.db")
    assert backup_names.restorable("ledger-20261101.db") and backup_names.restorable("hand-made.db")


def _cli(capsys, *argv):
    code = mcs_local_backup.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_verify_and_restore_place_a_plain_copy_the_records_code_opens(world, capsys, monkeypatch):
    homecare, backups, parent = world
    _stamp(monkeypatch, "20261101")
    _records(homecare, "合成メモ").close()
    local_backup.daily_homecare_backup()
    code, out = _cli(capsys, "list", "--verify")
    [row] = out["backups"]
    assert code == 0 and (row["kind"], row["check"]) == ("homecare_daily", "ok")
    assert row["migrations"]["core"] >= 1 and row["migrations"]["pharmacy"] >= 1
    target = parent / "restored"
    code, out = _cli(capsys, "restore", "--backup", "homecare-20261101.db",
                     "--destination", str(target))
    assert code == 0 and out["sha256"] == row["sha256"]
    assert sorted(os.listdir(target)) == ["homecare.db"]
    assert out["database"] == str(target / "homecare.db")
    homecare_store.connect(target / "homecare.db", MODULES).close()
    assert _notes(target / "homecare.db") == ["合成メモ"]


def test_restore_refuses_a_copy_without_the_foundation_migration(world, capsys):
    _homecare, backups, parent = world
    backups.mkdir(mode=0o700)
    fake = sqlite3.connect(backups / "homecare-20261101.db")
    fake.execute("CREATE TABLE schema_migrations(module, number, name, sha256, applied_at)")
    fake.commit()
    fake.close()
    code, out = _cli(capsys, "restore", "--backup", "homecare-20261101.db",
                     "--destination", str(parent / "restored"))
    assert code == 1 and out == {"error": "backup_homecare_schema_invalid"}
    assert not (parent / "restored").exists()


@pytest.mark.parametrize("damage", [
    "DELETE FROM schema_migrations WHERE module='core' AND number=2",
    "UPDATE schema_migrations SET name='other.sql' WHERE module='pharmacy' AND number=1",
    "UPDATE schema_migrations SET sha256='bad' WHERE module='core' AND number=1",
    "UPDATE schema_migrations SET module='unknown' WHERE module='pharmacy'",
    "DROP TABLE pharmacy_work_items",
    "DROP TABLE patient_files",
    "ALTER TABLE patient_files RENAME COLUMN size TO other_size",
    "ALTER TABLE patient_files RENAME COLUMN withdrawn_at TO other_withdrawn_at",
])
def test_missing_inventory_invalidates_the_old_marker_and_blocks_restore(world, monkeypatch, capsys, damage):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    with closing(sqlite3.connect(homecare)) as db:
        db.execute(damage)
        db.commit()
    backups.mkdir(mode=0o700)
    copy = backups / "homecare-20261101.db"
    shutil.copyfile(homecare, copy)
    st = copy.stat()
    copy.with_suffix(".db.ok").write_text(f"fk3 {st.st_size} {st.st_mtime_ns}")
    _stamp(monkeypatch, "20261101")
    assert not local_backup.marker_matches(str(copy))
    with pytest.raises(local_backup.MaintenanceError, match="backup_verify_failed"):
        local_backup.daily_homecare_backup()
    [listed] = mcs_local_backup.list_backups(verify=True)
    assert listed["check"] == "backup_homecare_schema_invalid"
    code, out = _cli(capsys, "restore", "--backup", copy.name, "--destination", str(parent / "restored"))
    assert code == 1 and out == {"error": "backup_homecare_schema_invalid"}
    assert not (parent / "restored").exists()


def test_unreadable_file_list_does_not_publish_an_empty_result(world, monkeypatch, capsys):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    backups.mkdir(mode=0o700)
    copy = backups / "homecare-20261101.db"
    shutil.copyfile(homecare, copy)

    def fail_read(path):
        raise sqlite3.OperationalError("synthetic read failure")

    monkeypatch.setattr(local_backup, "homecare_file_rows", fail_read)
    code, out = _cli(capsys, "restore", "--backup", copy.name, "--destination", str(parent / "restored"))
    assert code == 1 and out == {"error": "backup_io_or_policy_failed"}
    assert not (parent / "restored").exists()


def _file_row(db_path, sha, size, *, withdrawn=False):
    import homecare_records
    db = homecare_store.connect(db_path, MODULES)
    try:
        row = db.execute("SELECT count(*) AS n FROM staff").fetchone()
        if row["n"] == 0:
            import homecare_catalog
            registry = homecare_catalog.registry(["pharmacy"])
            actor = homecare_records.create(db, "staff", {"name": "合成"}, actor=None, registry=registry)["staff_id"]
            patient = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"},
                                              actor=actor, registry=registry)["patient_id"]
        else:
            actor = db.execute("SELECT staff_id FROM staff LIMIT 1").fetchone()["staff_id"]
            patient = db.execute("SELECT patient_id FROM patients LIMIT 1").fetchone()["patient_id"]
        db.execute(
            "INSERT INTO patient_files(patient_id,kind,title,taken_on,format,size,sha256,orientation,added_by,added_at,"
            "withdrawn_by,withdrawn_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (patient, "other", "合成", "", "jpeg", size, sha, 1, actor, 1.0,
             actor if withdrawn else None, 1.0 if withdrawn else None))
        db.commit() if db.in_transaction else None
    finally:
        db.close()


def _content(store_dir, sha, body=b"synthetic-image"):
    store_dir.mkdir(mode=0o700, exist_ok=True)
    import hashlib
    digest = hashlib.sha256(body).hexdigest()
    (store_dir / digest).write_bytes(body)
    return digest, len(body)


def test_preupdate_preserves_files_added_after_daily_until_discard(world):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    assert local_backup.daily_homecare_backup() is None
    live = homecare.parent / "homecare_files"
    body = b"%PDF-1.4 synthetic"
    sha, size = _content(live, "x", body)
    _file_row(homecare, sha, size)
    path = local_backup.preupdate_homecare_backup()
    (live / sha).unlink()
    assert local_backup.daily_homecare_files_backup()["pruned"] == 0
    target = parent / "restored"
    result = mcs_local_backup.restore(os.path.basename(path), destination=str(target))
    assert result["files_restored"] == 1 and result["files_missing"] == 0
    assert (target / "homecare_files" / sha).read_bytes() == body
    local_backup.discard_homecare_preupdate(path)
    assert not os.path.exists(path + ".files")
    assert local_backup.daily_homecare_files_backup()["pruned"] == 1


def test_preupdate_allows_cleaned_withdrawals_unless_hash_is_still_active(world):
    homecare, _, _ = world
    _records(homecare, "合成").close()
    sha = "b" * 64
    _file_row(homecare, sha, 10, withdrawn=True)
    kept = local_backup.preupdate_homecare_backup()
    assert local_backup._referenced_file_hashes(kept) == {}
    _file_row(homecare, sha, 10)
    with pytest.raises(local_backup.MaintenanceError, match="backup_files_failed"):
        local_backup.preupdate_homecare_backup()
    assert local_backup._homecare_copies("preupdate") == [kept]


@pytest.mark.parametrize("failure", [KeyboardInterrupt, SystemExit, RuntimeError])
def test_interrupted_preupdate_discards_only_incomplete_copy(world, monkeypatch, failure):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    local_backup.preupdate_homecare_backup()
    before = {p: p.read_bytes() for p in backups.glob("homecare-preupdate-*")}
    error = failure()

    def interrupt(*args, **kwargs):
        raise error

    monkeypatch.setattr(local_backup, "_backup_homecare_files", interrupt)
    with pytest.raises(failure) as caught:
        local_backup.preupdate_homecare_backup()
    assert caught.value is error
    assert {p: p.read_bytes() for p in backups.glob("homecare-preupdate-*")} == before


def test_missing_preupdate_content_discards_only_failed_snapshot(world):
    homecare, backups, _ = world
    _records(homecare, "合成").close()
    kept = local_backup.preupdate_homecare_backup()
    _file_row(homecare, "a" * 64, 10)
    with pytest.raises(local_backup.MaintenanceError, match="backup_files_failed"):
        local_backup.preupdate_homecare_backup()
    assert local_backup._homecare_copies("preupdate") == [kept]
    assert list(backups.glob("*.files")) == [backups / (os.path.basename(kept) + ".files")]


@pytest.mark.parametrize("still_shown", [False, True])
def test_withdrawn_content_leaves_the_store_with_the_last_copy_that_shows_it(world, monkeypatch, still_shown):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    live, store = homecare.parent / "homecare_files", backups / "homecare_files"
    sha, size = _content(live, "x")
    _file_row(homecare, sha, size)
    _stamp(monkeypatch, "20261101")
    assert local_backup.daily_homecare_backup() is None
    kept = local_backup.preupdate_homecare_backup()
    with closing(sqlite3.connect(homecare)) as db, db:
        db.execute("UPDATE patient_files SET withdrawn_at=2.0, withdrawn_by=added_by")
    if still_shown:                             # the same content, registered again
        _file_row(homecare, sha, size)
    else:
        (live / sha).unlink()                   # the live store's own cleanup
    for day in ("20261102", "20261103", "20261104", "20261105"):
        _stamp(monkeypatch, day)
        assert local_backup.daily_homecare_backup() is None
    # The daily copies all follow the withdrawal; the pre-update copy still shows the file.
    assert (store / sha).is_file()
    result = mcs_local_backup.restore(os.path.basename(kept), destination=str(parent / "before"))
    assert (result["files_restored"], result["files_missing"]) == (1, 0)
    local_backup.discard_homecare_preupdate(kept)
    assert local_backup.daily_homecare_files_backup()["pruned"] == (0 if still_shown else 1)
    assert (store / sha).is_file() == still_shown
    result = mcs_local_backup.restore("homecare-20261105.db", destination=str(parent / "after"))
    assert (result["files_restored"], result["files_missing"]) == (int(still_shown), 0)


def test_a_file_withdrawn_before_its_copy_is_made_still_reaches_the_store(world, monkeypatch):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    live, store = homecare.parent / "homecare_files", backups / "homecare_files"
    sha, size = _content(live, "x")
    withdrawn_first, other_size = _content(live, "x", b"synthetic-never-shown")
    _file_row(homecare, sha, size)
    _file_row(homecare, withdrawn_first, other_size, withdrawn=True)
    _stamp(monkeypatch, "20261101")
    with monkeypatch.context() as slow:         # the ledger copy is published, its files run out of time
        slow.setattr(local_backup, "_copy_one_file", lambda *_: "skipped_deadline")
        assert local_backup.daily_homecare_backup() == "skipped_files_failed"
    assert not (store / sha).exists()
    with closing(sqlite3.connect(homecare)) as db, db:
        db.execute("UPDATE patient_files SET withdrawn_at=2.0, withdrawn_by=added_by WHERE withdrawn_at IS NULL")
    _stamp(monkeypatch, "20261102")
    assert local_backup.daily_homecare_backup() is None
    assert os.listdir(store) == [sha]           # what no copy shows is not brought in
    (live / sha).unlink()                       # the live store's own cleanup
    result = mcs_local_backup.restore("homecare-20261101.db.xz", destination=str(parent / "before"))
    assert (result["files_restored"], result["files_missing"]) == (1, 0)


def test_a_file_list_that_named_withdrawn_rows_is_rebuilt_once(world, monkeypatch):
    import hashlib

    homecare, backups, _ = world
    _records(homecare, "合成").close()
    _file_row(homecare, "b" * 64, 10, withdrawn=True)
    _stamp(monkeypatch, "20261101")
    assert local_backup.daily_homecare_backup() is None
    manifest = backups / "homecare-20261101.db.files"
    current = manifest.read_bytes()
    payload = f"{'b' * 64} 10\n".encode()       # as v1.5.1 wrote it: every row, plain checksum
    manifest.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
    assert local_backup._referenced_file_hashes(backups / "homecare-20261101.db") == {}
    assert manifest.read_bytes() == current


def test_recheck_older_content_once_before_the_original_expires(world, monkeypatch):
    import homecare_files

    homecare, backups, parent = world
    live, store = homecare.parent / "homecare_files", backups / "homecare_files"
    sha, size = _content(live, "x")
    _file_row(homecare, sha, size)
    _stamp(monkeypatch, "20261101")
    kept = local_backup.preupdate_homecare_backup()
    assert kept is not None
    assert local_backup.daily_homecare_backup() is None
    with closing(sqlite3.connect(homecare)) as db, db:
        db.execute("UPDATE patient_files SET withdrawn_at=2.0, withdrawn_by=added_by")
    _stamp(monkeypatch, "20261102")
    assert local_backup.daily_homecare_backup() is None
    (store / sha).write_bytes(b"!" * size)
    counts = local_backup.daily_homecare_files_backup()
    assert counts["copied"] == 1 and counts["present"] == 0
    assert (store / sha).read_bytes() == (live / sha).read_bytes()
    assert local_backup.daily_homecare_files_backup()["present"] == 1
    with closing(homecare_store.connect(homecare, (), migrate=False)) as db:
        assert homecare_files.prune_withdrawn(db, live, days=30, now=31 * 86400) == 1
    assert local_backup.daily_homecare_files_backup()["present"] == 0
    target = parent / "restored"
    result = mcs_local_backup.restore(os.path.basename(kept), destination=str(target))
    assert (result["files_restored"], result["files_missing"]) == (1, 0)
    assert (target / "homecare_files" / sha).read_bytes() == b"synthetic-image"


def test_files_backup_copies_referenced_content_and_prunes_orphans(world, monkeypatch, tmp_path):
    homecare, backups, _ = world
    files_live = tmp_path / "data" / "homecare_files"
    files_backup = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(files_live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(files_backup))
    live = _records(homecare, "合成メモ")
    sha, size = _content(files_live, "x")
    try:
        _file_row(homecare, sha, size)
        _stamp(monkeypatch, "20261101")
        assert local_backup.daily_homecare_backup() is None
    finally:
        live.close()
    assert (files_backup / sha).is_file()
    counts = local_backup.daily_homecare_files_backup()
    assert counts["present"] == 1 and counts["copied"] == 0
    (files_backup / sha).write_bytes(b"!" * size)
    counts = local_backup.daily_homecare_files_backup()
    assert counts["present"] == 0 and counts["copied"] == 1
    assert (files_backup / sha).read_bytes() == (files_live / sha).read_bytes()
    # pruning: a file no copy references is removed, a planted symlink's target survives
    orphan = files_backup / ("0" * 64)
    orphan.write_bytes(b"orphan")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me")
    link = files_backup / ("1" * 64)
    try:
        link.symlink_to(outside)
    except OSError:
        link = None
    counts = local_backup.daily_homecare_files_backup()
    assert not orphan.exists() and counts["pruned"] >= 1
    if link is not None:
        assert outside.read_text() == "keep me" and not link.exists()


def test_pre_attachment_ledger_has_no_references_and_does_not_block_pruning(world):
    homecare, _, _ = world
    with closing(sqlite3.connect(homecare)) as db:
        db.execute("CREATE TABLE schema_migrations(module, number, name, sha256, applied_at)")
        for number, name, sql, digest in homecare_store._compiled_migrations(MODULES[0].migrations):
            if number >= local_backup.PATIENT_FILES_VERSION:
                break
            db.executescript(sql)
            db.execute("INSERT INTO schema_migrations VALUES ('core', ?, ?, ?, 1)", (number, name, digest))
        db.commit()
    assert local_backup._referenced_file_hashes(homecare) == {}


@pytest.mark.parametrize("damage", [("bad", 1), ("0" * 64, -1), ("0" * 64, 2)])
def test_bad_attachment_reference_cannot_authorize_pruning(world, damage):
    homecare, _, _ = world
    with closing(sqlite3.connect(homecare)) as db:
        db.execute("CREATE TABLE patient_files(sha256 TEXT, size INTEGER, withdrawn_at REAL)")
        db.executemany("INSERT INTO patient_files VALUES (?, ?, NULL)", [("0" * 64, 1), damage])
        db.commit()
    assert local_backup._referenced_file_hashes(homecare) is None
    assert not homecare.with_suffix(".db.files").exists()


@pytest.mark.parametrize("compressed", [False, True])
def test_truncated_file_list_never_prunes_referenced_attachments(world, monkeypatch, compressed):
    import lzma

    _, backups, _ = world
    store = backups / "homecare_files"
    store.mkdir(parents=True)
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    db_path = backups / "homecare-20261101.db"
    sidecar = backups / "homecare-20261101.db.files"
    refs = [_content(store, "x", body) for body in (b"one", b"two")]
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE patient_files(sha256 TEXT, size INTEGER, withdrawn_at REAL)")
        db.executemany("INSERT INTO patient_files VALUES (?, ?, NULL)", refs)
        db.commit()
    assert local_backup._referenced_file_hashes(db_path) == dict(refs)
    if compressed:
        db_path.with_suffix(".db.xz").write_bytes(lzma.compress(db_path.read_bytes()))
        db_path.unlink()
    intact = sidecar.read_bytes()
    for damaged in (b"", b"".join(intact.splitlines(keepends=True)[:-1]), f"{refs[0][0]} 3\n".encode()):
        sidecar.write_bytes(damaged)
        counts = local_backup.daily_homecare_files_backup()
        assert counts["present"] == 2 and counts["pruned"] == 0
        assert sidecar.read_bytes() == intact
        assert all((store / sha).is_file() for sha, _ in refs)


def test_old_manifest_timeout_preserves_files_and_prioritizes_the_newest_copy(world, monkeypatch):
    import lzma

    homecare, backups, _ = world
    live = homecare.parent / "homecare_files"
    store = backups / "homecare_files"
    backups.mkdir()
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    old = _content(store, "x", b"old")
    new = _content(live, "x", b"new")
    orphan = _content(store, "x", b"unreferenced")
    for name, entry in (("homecare-20261101.db", old), ("homecare-20261102.db", new)):
        with closing(sqlite3.connect(backups / name)) as db:
            db.execute("CREATE TABLE patient_files(sha256 TEXT, size INTEGER, withdrawn_at REAL)")
            db.execute("INSERT INTO patient_files VALUES (?, ?, NULL)", entry)
            db.commit()
    plain = backups / "homecare-20261101.db"
    compressed = backups / "homecare-20261101.db.xz"
    compressed.write_bytes(lzma.compress(plain.read_bytes()))
    plain.unlink()
    manifest = backups / "homecare-20261101.db.files"
    legacy = f"{old[0]} {old[1]}\n".encode()
    manifest.write_bytes(legacy)
    reads = []
    read = lzma.LZMAFile.read

    def expire_after_one_chunk(stream, size=-1):
        reads.append(size)
        return read(stream, size)

    with monkeypatch.context() as clock:
        clock.setattr(local_backup, "COMPRESS_CHUNK", 1024)
        clock.setattr(lzma.LZMAFile, "read", expire_after_one_chunk)
        clock.setattr(local_backup, "monotonic", lambda: float(bool(reads)))
        counts = local_backup.daily_homecare_files_backup(deadline=1)
    assert reads == [1024] and counts["copied"] == 1
    assert counts["skipped_deadline"] == counts["prune_skipped"] == 1
    assert counts["pruned"] == counts["unreadable_copies"] == 0
    assert manifest.read_bytes() == legacy and not list(backups.glob("probe-*"))
    assert all((store / sha).is_file() for sha, _ in (new, old, orphan))
    counts = local_backup.daily_homecare_files_backup()
    assert counts["pruned"] == 1 and not (store / orphan[0]).exists()
    assert manifest.read_bytes() != legacy and (store / old[0]).read_bytes() == b"old"


def test_expired_manifest_scan_never_replaces_the_file_list_or_prunes(world, monkeypatch):
    _, backups, _ = world
    store = backups / "homecare_files"
    store.mkdir(parents=True)
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    sha, size = _content(store, "x")
    with closing(sqlite3.connect(backups / "homecare-20261101.db")) as db:
        db.execute("CREATE TABLE patient_files(sha256 TEXT, size INTEGER, withdrawn_at REAL)")
        db.executemany("INSERT INTO patient_files VALUES (?, ?, NULL)", [(sha, size)] * 1000)
        db.commit()
    clock = [0]
    stop_at = local_backup.sql_deadline.stop_at

    def expire_during_query(db, deadline, **kwargs):
        stop_at(db, deadline, **kwargs)
        clock[0] = deadline

    monkeypatch.setattr(local_backup, "monotonic", lambda: clock[0])
    monkeypatch.setattr(local_backup.sql_deadline, "stop_at", expire_during_query)
    counts = local_backup.daily_homecare_files_backup(deadline=1)
    assert counts["skipped_deadline"] == counts["prune_skipped"] == 1
    assert counts["unreadable_copies"] == counts["pruned"] == 0
    assert (store / sha).is_file() and not list(backups.glob("*.files"))


def test_compressed_rotation_keeps_file_sidecar_and_references(world, monkeypatch, tmp_path):
    homecare, backups, _ = world
    files_live = tmp_path / "data" / "homecare_files"
    files_backup = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(files_live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(files_backup))
    live = _records(homecare, "合成メモ")
    sha, size = _content(files_live, "x")
    try:
        _file_row(homecare, sha, size)
        for day in ("20261101", "20261102", "20261103", "20261104"):
            _stamp(monkeypatch, day)
            assert local_backup.daily_homecare_backup() is None
    finally:
        live.close()
    compressed = backups / "homecare-20261102.db.xz"
    assert compressed.is_file()
    assert (backups / "homecare-20261102.db.files").is_file()
    assert local_backup._referenced_file_hashes(compressed) == {sha: size}
    counts = local_backup.daily_homecare_files_backup()
    assert counts["unreadable_copies"] == 0 and (files_backup / sha).is_file()


def test_files_backup_reports_missing_sources(world, monkeypatch, tmp_path):
    homecare, backups, _ = world
    files_live = tmp_path / "data" / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(files_live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(backups / "homecare_files"))
    live = _records(homecare, "合成メモ")
    try:
        _file_row(homecare, "f" * 64, 10)  # no content file exists for this row
        _stamp(monkeypatch, "20261101")
        assert local_backup.daily_homecare_backup() is None
    finally:
        live.close()
    counts = local_backup.daily_homecare_files_backup()
    assert counts["missing_source"] == 1


def test_restore_places_content_and_counts_missing(world, monkeypatch, tmp_path):
    homecare, backups, parent = world
    files_live = tmp_path / "data" / "homecare_files"
    files_backup = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(files_live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(files_backup))
    live = _records(homecare, "合成メモ")
    sha, size = _content(files_live, "x")
    try:
        _file_row(homecare, sha, size)
        _file_row(homecare, "e" * 64, 5)  # content never backed up
        _stamp(monkeypatch, "20261101")
        assert local_backup.daily_homecare_backup() is None
    finally:
        live.close()
    out = mcs_local_backup.restore("homecare-20261101.db", destination=str(parent / "restored"))
    assert out["files_restored"] == 1 and out["files_missing"] == 1
    assert (parent / "restored" / "homecare_files" / sha).is_file()


def test_an_unreadable_copy_stops_pruning_and_is_reported(world, monkeypatch, tmp_path):
    homecare, backups, _ = world
    files_live = tmp_path / "data" / "homecare_files"
    files_backup = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(files_live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(files_backup))
    live = _records(homecare, "合成メモ")
    sha, size = _content(files_live, "x")
    try:
        _file_row(homecare, sha, size)
        _stamp(monkeypatch, "20261101")
        assert local_backup.daily_homecare_backup() is None
    finally:
        live.close()
    # an older copy that cannot be read may be the only one naming this backed-up file
    only_copy = files_backup / ("0" * 64)
    only_copy.write_bytes(b"synthetic")
    (backups / "homecare-20261031.db").write_bytes(b"not a database")
    counts = local_backup.daily_homecare_files_backup()
    assert counts["unreadable_copies"] == 1 and counts["prune_skipped"] == 1 and counts["pruned"] == 0
    assert only_copy.is_file() and (files_backup / sha).is_file()
    assert local_backup._referenced_file_hashes(backups / "homecare-20261031.db") is None


def test_a_failing_files_pass_keeps_the_published_copy_and_is_reported(world, monkeypatch):
    homecare, backups, _ = world
    live = _records(homecare, "合成メモ")
    try:
        _stamp(monkeypatch, "20261101")

        def boom(**_kw):
            raise OSError("synthetic")

        monkeypatch.setattr(local_backup, "daily_homecare_files_backup", boom)
        assert local_backup.daily_homecare_backup() == "skipped_files_failed"
    finally:
        live.close()
    assert _notes(backups / "homecare-20261101.db") == ["合成メモ"]


def test_malformed_file_hashes_are_never_used_as_paths(world, monkeypatch, tmp_path):
    homecare, backups, parent = world
    files_live = tmp_path / "data" / "homecare_files"
    files_backup = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(files_live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(files_backup))
    files_live.mkdir(mode=0o700)
    (tmp_path / "data" / "escaped").write_bytes(b"abc")
    live = _records(homecare, "合成メモ")
    try:
        _file_row(homecare, "../escaped", 3)
        _stamp(monkeypatch, "20261101")
        assert local_backup.daily_homecare_backup() == "skipped_files_unreadable"
    finally:
        live.close()
    assert local_backup._referenced_file_hashes(backups / "homecare-20261101.db") is None
    counts = local_backup.daily_homecare_files_backup()
    assert counts["unreadable_copies"] == 1 and counts["prune_skipped"] == 1
    assert local_backup._copy_one_file("../escaped", 3, None) == "failed"
    assert not (backups / "escaped").exists()
    # a sidecar carrying a malformed name is not trusted; the copy is read again
    (backups / "homecare-20261101.db.files").write_text("../escaped 3\n", encoding="ascii")
    assert local_backup._referenced_file_hashes(backups / "homecare-20261101.db") is None
    out = mcs_local_backup.restore("homecare-20261101.db", destination=str(parent / "restored"))
    assert out["files_restored"] == 0 and out["files_missing"] == 1
    assert not (parent / "escaped").exists() and not (parent / "restored" / "homecare_files").exists()


def test_same_day_replacement_rebuilds_file_list(world, monkeypatch):
    homecare, backups, _ = world
    live = homecare.parent / "homecare_files"
    store = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    _records(homecare, "合成").close()
    _stamp(monkeypatch, "20261101")
    assert local_backup.daily_homecare_backup() is None
    today = backups / "homecare-20261101.db"
    assert local_backup._referenced_file_hashes(today) == {}
    sha, size = _content(live, "x")
    _file_row(homecare, sha, size)
    today.unlink()  # a replacement with the same name must not inherit the empty manifest
    assert local_backup.daily_homecare_backup() is None
    assert local_backup._referenced_file_hashes(today) == {sha: size}
    assert (store / sha).read_bytes() == (live / sha).read_bytes()


def test_truncated_compressed_copy_blocks_file_pruning(world, monkeypatch):
    import lzma

    _, backups, _ = world
    store = backups / "homecare_files"
    store.mkdir(parents=True)
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    sha, _ = _content(store, "x")
    (backups / "homecare-20261101.db.xz").write_bytes(lzma.compress(b"synthetic")[:-5])
    counts = local_backup.daily_homecare_files_backup()
    assert counts["unreadable_copies"] == counts["prune_skipped"] == 1
    assert (store / sha).exists() and not list(backups.glob("probe-*"))


def test_restore_rejects_same_size_damage_and_link(world, monkeypatch):
    homecare, backups, parent = world
    live = homecare.parent / "homecare_files"
    store = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    _records(homecare, "合成").close()
    entries = [_content(live, "x", body) for body in (b"one", b"two", b"three")]
    for sha, size in entries:
        _file_row(homecare, sha, size)
    _stamp(monkeypatch, "20261101")
    assert local_backup.daily_homecare_backup() is None
    damaged, linked, good = [sha for sha, _ in entries]
    (store / damaged).write_bytes(b"bad")
    (store / linked).unlink()
    (store / linked).symlink_to(live / linked)
    target = parent / "restored"
    with monkeypatch.context() as gone:         # the live store no longer holds them either
        gone.setattr(local_backup, "HOMECARE_FILES_DIR", str(parent / "no-live-files"))
        result = mcs_local_backup.restore("homecare-20261101.db", destination=str(target))
    assert result["files_restored"] == 1 and result["files_missing"] == 2
    assert list((target / "homecare_files").iterdir()) == [target / "homecare_files" / good]
    # the live store fills in what the backup store cannot prove, and is itself proven the same way
    (live / linked).write_bytes(b"bad")
    target = parent / "restored-with-live"
    result = mcs_local_backup.restore("homecare-20261101.db", destination=str(target))
    assert result["files_restored"] == 2 and result["files_missing"] == 1
    assert {path.name: path.read_bytes() for path in (target / "homecare_files").iterdir()} == {
        damaged: b"one", good: b"three"}


def test_damaged_source_is_reported_and_retried(world, monkeypatch):
    homecare, backups, _ = world
    live = homecare.parent / "homecare_files"
    store = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    _records(homecare, "合成").close()
    sha, size = _content(live, "x", b"one")
    _file_row(homecare, sha, size)
    (live / sha).write_bytes(b"bad")
    _stamp(monkeypatch, "20261101")
    assert local_backup.daily_homecare_backup() == "skipped_files_failed"
    assert not (store / sha).exists()
    (live / sha).write_bytes(b"one")
    assert local_backup.daily_homecare_backup() is None
    assert (store / sha).read_bytes() == b"one"


def test_unstored_files_precede_full_hash_rechecks(world, monkeypatch):
    homecare, backups, _ = world
    live = homecare.parent / "homecare_files"
    store = backups / "homecare_files"
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(live))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(store))
    entries = sorted(_content(live, "x", data) for data in (b"one", b"two", b"three"))
    store.mkdir(parents=True)
    for sha, size in entries[:-1]:
        (store / sha).write_bytes((live / sha).read_bytes())
    with closing(sqlite3.connect(backups / "homecare-20261101.db")) as db:
        db.execute("CREATE TABLE patient_files(sha256, size, withdrawn_at)")
        db.executemany("INSERT INTO patient_files VALUES (?, ?, NULL)", entries)
        db.commit()
    clock = [0]
    read = local_backup.homecare_content.read_verified

    def charge_read(*args):
        body = read(*args)
        clock[0] += 1
        return body

    monkeypatch.setattr(local_backup, "monotonic", lambda: clock[0])
    monkeypatch.setattr(local_backup.homecare_content, "read_verified", charge_read)
    counts = local_backup.daily_homecare_files_backup(deadline=1)
    assert counts["copied"] == counts["prune_skipped"] == 1
    assert counts["skipped_deadline"] == 2
    assert (store / entries[-1][0]).read_bytes() == (live / entries[-1][0]).read_bytes()
    broken, size = entries[0]
    (store / broken).write_bytes(b"x" * size)
    counts = local_backup.daily_homecare_files_backup()
    assert counts["copied"] == 1 and counts["present"] == 2
    assert (store / broken).read_bytes() == (live / broken).read_bytes()


def test_a_ledger_set_aside_keeps_its_files_or_is_not_made(world):
    homecare, backups, parent = world
    _records(homecare, "合成").close()
    live = homecare.parent / "homecare_files"
    sha, size = _content(live, "x")
    _file_row(homecare, sha, size)
    aside = local_backup.set_aside_homecare(str(homecare))
    os.unlink(os.path.join(local_backup.FILES_BACKUP_DIR, sha))       # an older version's daily cleanup
    result = mcs_local_backup.restore(os.path.basename(aside), destination=str(parent / "restored"))
    assert result["files_restored"] == 1 and result["files_missing"] == 0
    os.unlink(aside)
    # Only the backup store still has the content: it returns to the live store, which that cleanup leaves alone.
    os.rename(live / sha, os.path.join(local_backup.FILES_BACKUP_DIR, sha))
    aside = local_backup.set_aside_homecare(str(homecare))
    os.unlink(os.path.join(local_backup.FILES_BACKUP_DIR, sha))
    assert (live / sha).stat().st_size == size
    os.unlink(aside)
    (live / sha).unlink()
    with pytest.raises(local_backup.MaintenanceError, match="backup_files_failed"):
        local_backup.set_aside_homecare(str(homecare))
    assert not list(backups.glob("homecare-rollback-*.db"))


def test_set_aside_check_distinguishes_a_missing_directory_from_a_broken_link(world):
    _, backups, _ = world
    assert not local_backup.homecare_set_aside_kept()
    with patch.object(os, "lstat", side_effect=PermissionError):
        assert local_backup.homecare_set_aside_kept()
        assert local_backup.homecare_copy_status()["copy_state"] == "unknown"

    target = backups.with_name("store")
    backups.symlink_to(target, target_is_directory=True)
    assert local_backup.homecare_set_aside_kept()
    target.mkdir()
    assert not local_backup.homecare_set_aside_kept()
    (target / "homecare-rollback-20261101-000000-x.db").symlink_to("missing")
    assert local_backup.homecare_set_aside_kept()


def test_set_aside_check_counts_only_generated_names_in_this_installation(tmp_path, monkeypatch):
    own = tmp_path / "site[x]" / "backups"
    other = tmp_path / "sitex" / "backups"
    monkeypatch.setattr(local_backup, "BACKUP_DIR", str(own))
    own.mkdir(parents=True)
    other.mkdir(parents=True)
    (own / "homecare-rollback-manual.db").touch()
    copy = other / "homecare-rollback-20261101-000000-x.db"
    copy.touch()
    assert not local_backup.homecare_set_aside_kept()
    copy.rename(own / copy.name)
    assert local_backup.homecare_set_aside_kept()


def test_set_aside_check_holds_on_a_failed_or_interrupted_scan(world):
    _, backups, _ = world

    def interrupted():
        yield backups / "unrelated"
        raise FileNotFoundError

    with patch.object(os, "scandir", side_effect=PermissionError):
        assert local_backup.homecare_set_aside_kept()
    with patch.object(os, "scandir", return_value=closing(interrupted())):
        assert local_backup.homecare_set_aside_kept()


def _source_listing(backups, names, failure=None):
    """One scandir result, with an optional failure before, during or after delivery."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    if failure == "open":
        return PermissionError("synthetic open")

    def entries():
        for index, name in enumerate(names):
            if failure == "partial" and index == 1:
                raise OSError("synthetic partial listing")
            yield SimpleNamespace(name=name, path=str(backups / name))
        if failure == "end":
            raise OSError("synthetic end")

    @contextmanager
    def scan():
        if failure == "enter":
            raise OSError("synthetic enter")
        yield entries()
        if failure == "exit":
            raise OSError("synthetic exit")

    return scan()


@pytest.mark.parametrize("path_type", [str, Path, PurePath])
@pytest.mark.parametrize("root", ["data", "site[x]"])
@pytest.mark.parametrize("slot", [0, 1, 2], ids=["daily", "rollback", "preupdate"])
@pytest.mark.parametrize("failure", ["open", "enter", "partial", "end", "exit"])
def test_incomplete_source_listing_keeps_copy_order_and_never_prunes(world, slot, failure, path_type, root):
    homecare, backups, _ = world
    directory = path_type(backups.parent / root / "backups")
    live = homecare.parent / "homecare_files"
    store = backups / "homecare_files"
    daily = ["homecare-20261102.db.xz", "homecare-20261101.db.xz", "homecare-20261102.db"]
    rollback = [f"homecare-rollback-20261101-000000-{i}.db" for i in "ab"]
    preupdate = [f"homecare-preupdate-20261101-000000-{i}.db" for i in "ab"]
    files = {name: _content(live, "x", name.encode()) for name in daily + rollback + preupdate}
    # Only the corresponding scan can contribute each class. The plain copy wins if seen.
    groups = [daily + ["homecare-20261103.db.tmp", rollback[0]], rollback + [daily[2]],
              preupdate + ["homecare-preupdate-manual.db"]]
    results = [_source_listing(Path(directory), names, failure if i == slot else None) for i, names in enumerate(groups)]
    expected = [[daily[2], daily[1]], rollback[::-1], preupdate[::-1]]
    if failure in ("open", "enter"):
        expected[slot] = []
    elif failure == "partial":
        expected[slot] = groups[slot][:1]

    def references(path, *, deadline):
        sha, size = files[os.path.basename(path)]
        return {sha: size}

    with patch.object(local_backup, "BACKUP_DIR", directory), patch.object(os, "scandir", side_effect=results) as scan, \
            patch.object(local_backup, "_referenced_file_hashes", references), \
            patch.object(local_backup, "_copy_one_file", wraps=local_backup._copy_one_file) as copy, \
            patch.object(os, "listdir", wraps=os.listdir) as listed, patch.object(os, "unlink", wraps=os.unlink) as unlink:
        counts = local_backup.daily_homecare_files_backup()
    order = expected[0] + expected[2] + expected[1] if expected[0] else []
    assert [c.args[0] for c in scan.call_args_list] == [str(directory)] * (3 if order else 1)
    assert [c.args[0] for c in copy.call_args_list] == [files[name][0] for name in order]
    assert counts == dict(copied=len(order), present=0, missing_source=0, failed=0, skipped_deadline=0,
                          pruned=0, unreadable_copies=0, prune_skipped=1)
    listed.assert_not_called()
    unlink.assert_not_called()
    assert store.exists() == bool(order)


@pytest.mark.parametrize("failure", [None, "end"])
def test_no_daily_source_never_prepares_the_store(world, failure):
    _, backups, _ = world
    names = ["homecare-preupdate-20261101-000000-x.db", "homecare-20261102.db.ok"]
    with patch.object(os, "scandir", side_effect=[_source_listing(backups, names, failure)]) as scan, \
            patch.object(os, "makedirs") as mkdir, patch.object(os, "chmod") as chmod:
        counts = local_backup.daily_homecare_files_backup()
    scan.assert_called_once_with(str(backups))
    mkdir.assert_not_called()
    chmod.assert_not_called()
    if failure:
        assert counts is not None and counts["prune_skipped"] == 1 and sum(counts.values()) == 1
    else:
        assert counts is None


@pytest.mark.parametrize("path_type", [str, Path, PurePath])
def test_failed_listing_protects_the_only_copy_through_live_expiry_then_prunes_in_order(world, monkeypatch, path_type):
    import homecare_files

    homecare, backups, parent = world
    monkeypatch.setattr(local_backup, "BACKUP_DIR", path_type(backups))
    live, store = homecare.parent / "homecare_files", backups / "homecare_files"
    sha, size = _content(live, "x")
    _file_row(homecare, sha, size)
    _stamp(monkeypatch, "20261101")
    kept = local_backup.preupdate_homecare_backup()
    assert kept is not None
    with closing(sqlite3.connect(homecare)) as db, db:
        db.execute("UPDATE patient_files SET withdrawn_at=2.0, withdrawn_by=added_by")
    assert local_backup.daily_homecare_backup() is None
    assert (store / sha).is_file()
    a, b = sorted(_content(store, "x", body)[0] for body in (b"unused-a", b"unused-b"))
    listings = [_source_listing(backups, ["homecare-20261101.db"]), _source_listing(backups, []), PermissionError()]
    with patch.object(os, "scandir", side_effect=listings):
        counts = local_backup.daily_homecare_files_backup()
    assert counts is not None
    assert counts["prune_skipped"] == 1 and counts["pruned"] == 0
    assert all((store / name).is_file() for name in (a, b, sha))
    with closing(homecare_store.connect(homecare, (), migrate=False)) as db:
        assert homecare_files.prune_withdrawn(db, live, days=30, now=31 * 86400) == 1
    assert not (live / sha).exists()

    with patch.object(os, "listdir", return_value=[b, sha, a]) as listed, \
            patch.object(os, "unlink", wraps=os.unlink) as unlink:
        counts = local_backup.daily_homecare_files_backup()
    listed.assert_called_once_with(str(store))
    assert [c.args[0] for c in unlink.call_args_list] == [str(store / b), str(store / a)]
    assert counts is not None
    assert counts["pruned"] == 2 and counts["prune_skipped"] == 0
    target = parent / "restored"
    result = mcs_local_backup.restore(os.path.basename(kept), destination=str(target))
    assert (result["files_restored"], result["files_missing"]) == (1, 0)
    assert (target / "homecare_files" / sha).read_bytes() == b"synthetic-image"


@pytest.mark.parametrize("outcome, unreadable, reason", [
    ("published", False, "skipped_files_failed"),
    ("published", True, "skipped_files_unreadable"),
    (None, False, None),
    ("skipped_deadline", False, "skipped_deadline"),
    ("skipped_disk_low", False, "skipped_disk_low"),
])
def test_listing_failure_respects_publication_and_skip_priority(world, outcome, unreadable, reason):
    homecare, backups, _ = world
    homecare.touch()
    listings = [_source_listing(backups, ["homecare-20261101.db"]), PermissionError(), _source_listing(backups, [])]
    with patch.object(local_backup, "_daily_copy", return_value=outcome), \
            patch.object(os, "scandir", side_effect=listings) as scan, \
            patch.object(local_backup, "_referenced_file_hashes", return_value=None if unreadable else {}), \
            patch.object(local_backup, "compress_rotated_backups") as compress:
        assert local_backup.daily_homecare_backup() == reason
    assert scan.call_count == 3
    if outcome == "skipped_disk_low":
        compress.assert_not_called()
    else:
        compress.assert_called_once_with("homecare", None)


def test_failed_first_listing_is_reported_after_publication(world):
    homecare, backups, _ = world
    homecare.touch()
    with patch.object(local_backup, "_daily_copy", return_value="published"), \
            patch.object(os, "scandir", side_effect=PermissionError) as scan, \
            patch.object(local_backup, "compress_rotated_backups") as compress:
        assert local_backup.daily_homecare_backup() == "skipped_files_failed"
    scan.assert_called_once_with(str(backups))
    compress.assert_called_once_with("homecare", None)
    assert not (backups / "homecare_files").exists()


def _site(tmp_path, monkeypatch, name, path_type=str):
    """Point the module at an installation called ``name``; its data directory."""
    data = tmp_path / name / "data"
    data.mkdir(parents=True)
    monkeypatch.setattr(local_backup, "HOME", str(data.parent))
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(data / "homecare.db"))
    monkeypatch.setattr(local_backup, "BACKUP_DIR", path_type(data / "backups"))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(data / "backups/homecare_files"))
    monkeypatch.setattr(local_backup, "HOMECARE_FILES_DIR", str(data / "homecare_files"))
    return data


def _state(folder):
    """Names, kinds, modes, times and bytes under ``folder``."""
    return {str(p.relative_to(folder)): (p.lstat().st_mode, p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in [folder, *folder.rglob("*")]}


def _fill_copies(data, sha, size, *, days, updates):
    """Verified copies of a ledger that shows one file, named as the backup names them."""
    backups = data / "backups"
    backups.mkdir(exist_ok=True)
    names = [f"homecare-202611{day:02}.db" for day in range(1, days + 1)]
    names += [f"homecare-preupdate-20261101-00000{i}-x.db" for i in range(updates)]
    for name in names:
        with closing(sqlite3.connect(backups / name)) as db, db:
            db.execute("CREATE TABLE patient_files(sha256 TEXT, size INTEGER, withdrawn_at REAL)")
            db.execute("INSERT INTO patient_files VALUES (?, ?, NULL)", (sha, size))
        local_backup._write_ok_marker(str(backups / name))
    return backups


SITES = [("site[x]", "sitex"), ("site?", "site1"), ("site*", "site-other")]


@pytest.mark.parametrize("path_type", [str, Path, PurePath])
@pytest.mark.parametrize("name, sibling", SITES)
def test_an_installation_its_path_matches_as_a_pattern_is_never_touched(world, tmp_path, monkeypatch, name, sibling,
                                                                       path_type):
    other = tmp_path / sibling / "data"
    other.mkdir(parents=True)
    foreign_sha, foreign_size = _content(other / "homecare_files", "x", b"synthetic-other")
    foreign = _fill_copies(other, foreign_sha, foreign_size, days=5, updates=5)
    (foreign / "homecare-rollback-20261101-000000-x.db").write_bytes(b"synthetic")
    before = _state(other)

    data = _site(tmp_path, monkeypatch, name, path_type)
    # Without a copy of its own, nothing of the other installation stands in for one.
    assert local_backup.homecare_copy_status() == {"last_backup": None, "days_with_content": 0, "copy_state": "missing"}
    (data / "backups").mkdir()
    assert local_backup.homecare_copy_status()["copy_state"] == "missing"
    assert local_backup.daily_homecare_files_backup() is None
    assert local_backup.compress_rotated_backups("homecare") == 0
    assert not local_backup.homecare_set_aside_kept()
    local_backup.rotate_homecare_preupdate()
    for path in foreign.glob("homecare-preupdate-*.db"):
        local_backup.discard_homecare_preupdate(str(path))
    assert _state(other) == before

    sha, size = _content(data / "homecare_files", "x", b"synthetic-own")
    _content(data / "homecare_files", "x", b"synthetic-other")      # would be copied if the other ledger were read
    backups = _fill_copies(data, sha, size, days=3, updates=4)
    store = backups / "homecare_files"
    orphan, _ = _content(store, "x", b"synthetic-orphan")
    store.chmod(0o755)
    counts = local_backup.daily_homecare_files_backup()
    assert counts is not None
    assert (counts["copied"], counts["pruned"], counts["prune_skipped"]) == (1, 1, 0)
    assert os.listdir(store) == [sha] and orphan != sha and store.stat().st_mode & 0o777 == 0o700
    status = local_backup.homecare_copy_status()
    assert (status["last_backup"], status["days_with_content"]) == ("20261103", 3)
    assert local_backup.compress_rotated_backups("homecare") == 2
    local_backup.rotate_homecare_preupdate()
    assert [os.path.basename(p) for p in local_backup._homecare_copies("preupdate")] == [
        f"homecare-preupdate-20261101-00000{i}-x.db" for i in (1, 2, 3)]
    assert not (backups / "homecare-preupdate-20261101-000000-x.db.files").exists()
    assert _state(other) == before


@pytest.mark.parametrize("name, sibling", SITES)
def test_daily_rotation_in_a_pattern_like_path_removes_only_its_own_copies(world, tmp_path, monkeypatch, name, sibling):
    other = tmp_path / sibling / "data"
    other.mkdir(parents=True)
    _fill_copies(other, "a" * 64, 1, days=5, updates=0)
    before = _state(other)
    data = _site(tmp_path, monkeypatch, name)
    _records(data / "homecare.db", "合成").close()
    for day in range(6, 10):
        _stamp(monkeypatch, f"202611{day:02}")
        assert local_backup.daily_homecare_backup() is None
    assert sorted(p.name for p in (data / "backups").iterdir() if p.name.endswith((".db", ".xz"))) == [
        "homecare-20261107.db.xz", "homecare-20261108.db.xz", "homecare-20261109.db"]
    assert _state(other) == before


@pytest.mark.parametrize("root", ["data", "site[x]"])
@pytest.mark.parametrize("failure", ["open", "enter", "partial", "end", "exit"])
def test_an_incomplete_listing_stops_rotation_compression_and_status(world, tmp_path, monkeypatch, failure, root):
    data = _site(tmp_path / "own", monkeypatch, root)
    backups = _fill_copies(data, "a" * 64, 1, days=5, updates=5)
    names = sorted(os.listdir(backups))
    before = _state(data)
    for action, result in (
            (lambda: local_backup._after_daily_publish("homecare", local_backup._valid_homecare, None), "published"),
            (lambda: local_backup.compress_rotated_backups("homecare"), 0),
            (local_backup.rotate_homecare_preupdate, None),
            (local_backup.homecare_copy_status, {"last_backup": None, "days_with_content": None, "copy_state": "unknown"})):
        with patch.object(os, "scandir", side_effect=[_source_listing(backups, names, failure)]) as scan:
            assert action() == result
        scan.assert_called_once_with(str(backups))
        assert _state(data) == before


@pytest.mark.parametrize("directory", [None, b"", b".", 0], ids=repr)
def test_a_directory_that_is_no_text_path_never_lists_the_working_directory(world, tmp_path, monkeypatch, directory):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    _fill_copies(work, "a" * 64, 1, days=5, updates=5)
    for path in (work / "backups").iterdir():
        path.rename(work / path.name)
    before = _state(work)
    monkeypatch.setattr(local_backup, "BACKUP_DIR", directory)
    with patch.object(os, "scandir") as scan:
        assert local_backup.homecare_set_aside_kept()
        assert local_backup._homecare_file_sources() == ([], False)
        counts = local_backup.daily_homecare_files_backup()
        assert counts is not None and counts["prune_skipped"] == 1 and sum(counts.values()) == 1
        assert local_backup.compress_rotated_backups("homecare") == 0
        assert local_backup.homecare_copy_status()["copy_state"] == "unknown"
        local_backup.rotate_homecare_preupdate()
        local_backup.discard_homecare_preupdate("homecare-preupdate-20261101-000000-x.db")
    scan.assert_not_called()
    assert _state(work) == before and not os.path.exists(local_backup.FILES_BACKUP_DIR)


@pytest.mark.parametrize("path_type", [str, Path, PurePath])
def test_discard_removes_only_the_exact_generated_path_in_this_installation(world, tmp_path, monkeypatch, path_type):
    data = _site(tmp_path, monkeypatch, "site[x]", path_type)
    backups = _fill_copies(data, "a" * 64, 1, days=1, updates=2)
    other = _fill_copies(_site(tmp_path, monkeypatch, "sitex"), "a" * 64, 1, days=0, updates=2)
    monkeypatch.setattr(local_backup, "BACKUP_DIR", path_type(backups))
    name = "homecare-preupdate-20261101-000000-x.db"
    (backups / "homecare-preupdate-1.5.2.db").write_bytes(b"synthetic hand copy")
    (backups / "homecare_files").mkdir()
    (backups / (name + ".files")).touch()
    before = _state(tmp_path)
    for path in (None, "", name, str(other / name), f"{backups}/../backups/{name}",
                 f"{backups}/homecare_files/../{name}", f"{backups}//{name}", str(backups / "homecare-20261101.db"),
                 str(backups / "homecare-preupdate-1.5.2.db"), str(backups / (name + ".files")), str(backups)):
        local_backup.discard_homecare_preupdate(path)
        assert _state(tmp_path) == before
    local_backup.discard_homecare_preupdate(os.path.join(local_backup.BACKUP_DIR, name))
    assert not (backups / name).exists() and not (backups / (name + ".files")).exists()
    assert len(list(backups.glob("*.db"))) == 3 and (other / name).exists()


@pytest.mark.parametrize("invalid", [os.fsencode])
def test_discard_rejects_a_non_text_path(world, invalid):
    _, backups, _ = world
    backups.mkdir(exist_ok=True)
    copy = backups / "homecare-preupdate-20261101-000000-x.db"
    copy.touch()
    local_backup.discard_homecare_preupdate(invalid(copy))
    assert copy.exists()
