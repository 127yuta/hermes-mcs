"""Home-care store migration integrity checks, fully synthetic."""
import hashlib
import os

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
