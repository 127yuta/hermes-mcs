"""Home-care store migration integrity checks, fully synthetic."""
import hashlib
import os

import pytest

import homecare_modules
import homecare_store


def test_compiled_migrations_verify_the_digest_from_current_bytes_when_metadata_is_preserved(tmp_path):
    folder = tmp_path / "migrations"
    folder.mkdir()
    path = folder / "0001_first.sql"
    original = b"SELECT 1;\n"
    replaced = b"SELECT 2;\n"
    assert len(original) == len(replaced)
    path.write_bytes(original)
    first = homecare_store._compiled_migrations(folder)
    stamp = path.stat()
    path.write_bytes(replaced)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert (path.stat().st_mtime_ns, path.stat().st_size) == (stamp.st_mtime_ns, stamp.st_size)

    second = homecare_store._compiled_migrations(folder)
    assert second is not first
    assert second[0][2] == replaced.decode("utf-8")
    assert second[0][3] == hashlib.sha256(replaced).hexdigest()


def test_connect_reads_one_plan_and_checks_the_current_files_on_every_open(tmp_path, monkeypatch):
    path = tmp_path / "homecare.db"
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_foundation.sql").write_text("CREATE TABLE example (n INTEGER);\n")
    modules = [homecare_modules.Module("core", "共通", folder)]
    calls = []
    compile_files = homecare_store._compiled_migrations

    def counted(source):
        calls.append(source)
        return compile_files(source)

    monkeypatch.setattr(homecare_store, "_compiled_migrations", counted)
    homecare_store.connect(path, modules).close()
    assert calls == [folder]

    step = folder / "0002_row.sql"
    step.write_text("INSERT INTO example VALUES(1);\n")
    db = homecare_store.connect(path, modules)
    try:
        assert db.execute("SELECT n FROM example").fetchone()[0] == 1
        assert calls == [folder, folder]
    finally:
        db.close()

    stamp = step.stat()
    step.write_text("INSERT INTO example VALUES(2);\n")
    os.utime(step, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(RuntimeError, match="applied homecare migration changed"):
        homecare_store.connect(path, modules)
    assert calls == [folder] * 3
