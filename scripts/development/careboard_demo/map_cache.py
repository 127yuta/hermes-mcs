"""Reuse a verified, converted road file only within a trusted build cache. Never open it as SQL."""
import gzip
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
import zlib

from . import inspect_artifact as inspect
from .bundle_contract import ROAD

SOURCES = (
    "mcs/homecare/core/homecare_map_builder.py", "mcs/homecare/core/homecare_osm.py",
    "mcs/homecare/core/homecare_store.py", "mcs/homecare/core/homecare_map_source.py",
    "mcs/homecare/core/homecare_locations.py", "mcs/core/safe_io.py", "mcs/core/mcs_util.py",
)
_MAX_EXPANDED = 2 * 1024**3  # homecare_map_builder.MAX_BYTES
_MISS = (OSError, ValueError, TypeError, KeyError, RecursionError, zlib.error)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def key(root, center, radius, pin):
    """Identify the pinned input and the actual converter, independently of the release label."""
    runtime = (platform.system(), platform.release(), platform.machine(), sys.version,
               sqlite3.sqlite_version, zlib.ZLIB_VERSION, zlib.ZLIB_RUNTIME_VERSION)
    digest = sha256(_json((1, runtime, center, radius, pin)))
    # This file owns the gzip settings. The selected release owns the SQLite schema and conversion.
    # Edits to the rest of the generator do not change a road file, so they must not rebuild it.
    root = root.resolve()
    for path in (Path(__file__).resolve(), *(root / name for name in SOURCES)):
        if path.resolve() != path or not path.is_file():
            raise ValueError("missing map converter input")
        with path.open("rb") as source:
            digest.update(file_digest(source, "sha256").digest())
    return digest.hexdigest()


def compress(path, target):
    """Write one stable gzip and identify both the download and the restored database."""
    with path.open("rb") as raw, target.open("xb") as packed:
        digest = file_digest(raw, "sha256").hexdigest()
        raw.seek(0)
        # A UI-only rebuild must not change the road asset's identity.
        with gzip.GzipFile(filename="", mode="wb", fileobj=packed, compresslevel=6, mtime=0) as compressed:
            shutil.copyfileobj(raw, compressed)
    with target.open("rb") as packed:
        compressed_digest = file_digest(packed, "sha256").hexdigest()
    return {"format": "gzip", "compressed_bytes": target.stat().st_size, "compressed_sha256": compressed_digest,
            "bytes": path.stat().st_size, "digest": digest}


def _entry(directory, identity, output):
    if not re.fullmatch("[0-9a-f]{64}", identity) or directory.is_symlink() or output.is_symlink():
        raise ValueError("invalid map cache path")
    entry = directory / identity
    site = output.resolve()
    if directory.resolve().is_relative_to(site) or site.is_relative_to(entry.resolve()):
        raise ValueError("overlapping map cache and site")
    return entry


def _read(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
        raise ValueError("invalid map cache file")
    with path.open("rb") as stream:
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ValueError("unstable map cache file")
    return data


def _checked_gzip(path, region):
    inspect._check_region(region)
    if region.get("format") != "gzip" or region["bytes"] > _MAX_EXPANDED:
        raise ValueError("invalid map size or format")
    data = _read(path, inspect.LIMIT_BYTES)
    if not inspect._single_gzip(region, {"bytes": len(data), "sha256": sha256(data).hexdigest()}):
        raise ValueError("map archive mismatch")
    # gzip.open accepts concatenated members and padding. Require a single CRC-checked member,
    # with bounded input and output chunks even if the claimed expansion is enormous.
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    digest, size = sha256(), 0
    for start in range(0, len(data), 65536):
        pending = data[start:start + 65536]
        while pending:
            block = decoder.decompress(pending, min(1024**2, region["bytes"] - size + 1))
            size += len(block)
            if decoder.unused_data or size > region["bytes"]:
                raise ValueError("unexpected map data")
            digest.update(block)
            pending = decoder.unconsumed_tail
    if not decoder.eof or size != region["bytes"] or digest.hexdigest() != region["digest"]:
        raise ValueError("map content mismatch")
    return data


def _manifest(identity, region):
    # Bind all metadata, including the drawing/route counts, to this cache entry.
    checksum = sha256(_json((identity, region))).hexdigest()
    return _json({"identity": identity, "map": region, "checksum": checksum})


def restore(directory, identity, output, center, radius, pin):
    """Return a hit only after validating both representations, before creating any site asset."""
    try:
        entry = _entry(directory, identity, output)
        if entry.is_symlink() or {p.name for p in entry.iterdir()} != {"map.json", ROAD}:
            return None
        raw = _read(entry / "map.json", 4096)
        region = inspect._metadata(BytesIO(raw))["map"]
        if (raw != _manifest(identity, region) or region["center"] != list(center)
                or region["radius"] != radius or region["edition"] != pin["edition"]):
            return None
        data = _checked_gzip(entry / ROAD, region)
        with TemporaryDirectory(dir=output) as temporary:
            copy = Path(temporary) / ROAD
            copy.write_bytes(data)
            os.link(copy, output / ROAD)  # Publish exclusively, never hard-link the actual cache.
        return {**region, "center": center}
    except _MISS:
        return None


def save(directory, identity, output, region):
    """Stage the complete pair before retiring a stale entry. A cache failure never blocks Pages."""
    try:
        entry = _entry(directory, identity, output)
        region = {**region, "center": list(region["center"])}
        data = _checked_gzip(output / ROAD, region)
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory) as temporary:
            staged = Path(temporary) / "new"
            staged.mkdir()
            (staged / ROAD).write_bytes(data)
            (staged / "map.json").write_bytes(_manifest(identity, region))
            if entry.exists() or entry.is_symlink():
                entry.rename(Path(temporary) / "old")
            staged.rename(entry)
    except _MISS:
        return
