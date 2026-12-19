"""同梱の公式医薬品マスターから、薬の検索だけに使う私有ファイルを作り、検査して読む。

The file adds search hints per official medicine code (drug-price code, whole
kana, generic flag, form class) with the master's edition and SHA. It never
widens what can be chosen: the catalogue joins it only to products of the
approved dictionary, ignores codes the dictionary does not hold, and searches
without it when it is absent, foreign or damaged. The private dictionary, its
format and its converter stay unchanged; the file lives at a fixed place under
MCS_ROOT and is never named in the config.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from typing import NamedTuple

from mcs_util import HOME
from safe_io import atomic_write, make_private_dirs, read_regular_nofollow

SCHEMA = "mcs-drug-search/1"
FILENAME = "drug-search.json"
MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 100000
STATES = ("missing", "invalid", "stale", "active")


class Hints(NamedTuple):
    """One validated search file: its edition, the dictionary id it matches, and rows."""
    edition: str
    dict_id: str
    source_sha256: str
    # code -> (drug_price, kana, generic True/False/None, form_code)
    rows: dict
    signature: tuple


def path(home: str | None = None) -> Path:
    """The fixed location under MCS_ROOT (the module HOME unless given)."""
    return Path(home or HOME).resolve() / "data" / "drug-search" / FILENAME


def dict_id(edition: str, archive_sha256: str) -> str:
    """The dictionary id import_drug_master.convert gives a dictionary of this master."""
    return f"mhlw-y-{edition}-{archive_sha256[:12]}"


def _signature(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def signature(where: Path) -> tuple | None:
    """The file's identity without reading it (a cache key); None when it cannot be seen."""
    try:
        return _signature(os.stat(where, follow_symlinks=False))
    except OSError:
        return None


def _row(value) -> tuple | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    drug_price, kana, generic, form_code = value
    if (not isinstance(drug_price, str) or not re.fullmatch(r"[A-Za-z0-9]{0,12}", drug_price)
            or not isinstance(kana, str) or len(kana) > 64 or any(ord(c) < 32 for c in kana)
            or generic not in (True, False, None)
            or not isinstance(form_code, str) or not re.fullmatch(r"[0-9]?", form_code)):
        return None
    return drug_price, kana, generic, form_code


def _parse(raw: bytes, info: os.stat_result) -> Hints | None:
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return None
    if (not isinstance(document, dict) or document.get("schema") != SCHEMA
            or not isinstance(document.get("edition"), str)
            or not re.fullmatch(r"[0-9]{8}", document["edition"])
            or not isinstance(document.get("source_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", document["source_sha256"])
            or document.get("dict_id") != dict_id(document["edition"], document["source_sha256"])
            or not isinstance(document.get("rows"), dict) or len(document["rows"]) > MAX_ROWS):
        return None
    rows = {}
    for code, value in document["rows"].items():
        row = _row(value)
        if row is None or not re.fullmatch(r"[0-9]{1,9}", code):
            return None
        rows[code] = row
    return Hints(document["edition"], document["dict_id"], document["source_sha256"],
                 rows, _signature(info))


def load(where: Path | None = None) -> Hints | None:
    """The validated hints of an owner-private regular file; None when absent or unusable.

    Never raises: a missing, shared, oversized or damaged file only turns the hints off."""
    where = where or path()
    try:
        raw, info = read_regular_nofollow(where, MAX_BYTES, ValueError, with_stat=True)
    except (OSError, ValueError):
        return None
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or len(raw) > MAX_BYTES:
        return None
    return _parse(raw, info)


def state(expected_dict_id: str | None, where: Path | None = None) -> dict:
    """missing / invalid / stale (another edition than expected) / active, read-only."""
    where = where or path()
    hints = load(where)
    if hints is None:
        current = ("missing" if signature(where) is None else "invalid")
    else:
        current = "stale" if expected_dict_id and hints.dict_id != expected_dict_id else "active"
    return {"state": current, "path": str(where),
            "edition": hints.edition if hints else None,
            "dict_id": hints.dict_id if hints else None,
            "rows": len(hints.rows) if hints else None}


def build(*, home: str | None = None, directory: Path | None = None) -> dict:
    """Write the search file of the bundled master (0600, temp file then rename).

    Reads the bundle with the importer's checks (archive/CSV SHA, layout, values);
    the dictionary, config, ledger and network are not touched."""
    import import_drug_master as importer
    manifest, archive = importer.load_bundled_master(directory or importer.BUNDLE)
    fields = importer.search_fields(archive, manifest)
    document = {"schema": SCHEMA, "edition": manifest["edition"], "layout": importer.LAYOUT,
                "source_sha256": manifest["archive_sha256"],
                "csv_sha256": manifest["csv_sha256"],
                "dict_id": dict_id(manifest["edition"], manifest["archive_sha256"]),
                "rows": {code: [f["drug_price"], f["kana"], f["generic"], f["form_code"]]
                         for code, f in sorted(fields.items())}}
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise importer.MasterError("search_file_byte_bound")
    target = path(home)
    make_private_dirs(target.parent)
    info = target.parent.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise importer.MasterError("private_output_directory")
    atomic_write(str(target), lambda stream: stream.write(raw), mode=0o600,
                 binary=True, makedirs=False)
    return {"path": str(target), "edition": document["edition"], "rows": len(fields),
            "dict_id": document["dict_id"],
            "generic_known": sum(f["generic"] is not None for f in fields.values())}
