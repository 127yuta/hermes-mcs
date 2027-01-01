"""Keep a deterministic /app archive and check the contents of both shipped archives."""
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
import stat
import zipfile

from . import python_assets

ROAD = "kitakyushu.sqlite.gz"  # the converted roads' name inside the build and its cache
TZ_FILES = frozenset((
    "tzdata/__init__.py", "tzdata/zoneinfo/__init__.py", "tzdata/zoneinfo/Asia/__init__.py",
    "tzdata/zoneinfo/Asia/Tokyo", "tzdata-2025.3.dist-info/licenses/LICENSE",
    "tzdata-2025.3.dist-info/licenses/licenses/LICENSE_APACHE",
))
REQUIRED = frozenset((*python_assets.ENTRIES, "kitakyushu.tsv", "operations.json"))
_OFFICE_FILES = REQUIRED | TZ_FILES | frozenset((*python_assets.DATA, *python_assets.DICTIONARIES))
_MAX_EXPANDED = 96 * 1024 * 1024
# Extra data and the platform-specific name shipped by the pinned Pyodide standard library.
_STDLIB_EXTRA = frozenset((
    "_sysconfigdata__emscripten_wasm32-emscripten.py",
    "site-packages/README.txt", "tomllib/mypy.ini", "_pyrepl/mypy.ini", "_pyodide/py.typed",
    "pyodide/py.typed", "ctypes/macholib/README.ctypes", "ctypes/macholib/fetch_macholib",
    "ctypes/macholib/fetch_macholib.bat",
))


def _check_name(name):
    if name in _OFFICE_FILES or re.fullmatch(
            r"(?:mcs/(?:[A-Za-z0-9_]+/)*|adapters/common/)[A-Za-z_]\w*\.py", name, re.ASCII):
        return
    path = PurePosixPath(name)
    # The generator only packs the migration folders the tree's shipped declaration names. The shape is
    # checked here because the declaration of the tree that built the archive is not part of the archive.
    if not re.fullmatch(r"mcs/homecare/[a-z][a-z0-9_]*/migrations", str(path.parent), re.ASCII) \
            or not re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", path.name):
        raise ValueError("unapproved_office_member")


def _safe_entries(archive):
    """Inspect the central directory before reading any bodies or walking nested paths."""
    entries = archive.infolist()
    if not entries or len(entries) > 8192 or not 0 < sum(item.file_size for item in entries) <= _MAX_EXPANDED:
        raise ValueError("zip_size")
    names = set()
    for item in entries:
        name = item.filename.removesuffix("/")
        mode = stat.S_IFMT(item.external_attr >> 16)
        if (not name or item.orig_filename != item.filename or "\\" in name or ":" in name
                or any(part in ("", ".", "..") for part in name.split("/")) or name.casefold() in names
                or mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG) or item.flag_bits & 1
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise ValueError("unsafe_zip_member")
        names.add(name.casefold())
    return entries


def office_members(archive):
    """Read every approved member with CRC checks. Nested containers have no place inside /app."""
    members = {}
    for entry in _safe_entries(archive):
        name = entry.filename
        _check_name(name)
        data = archive.read(entry)
        if (len(data) != entry.file_size or not data and name not in TZ_FILES
                or data.startswith((b"PK\x03\x04", b"\x1f\x8b")) or zipfile.is_zipfile(BytesIO(data))):
            raise ValueError("invalid_office_content")
        members[name] = sha256(data).hexdigest()
    if not REQUIRED.issubset(members):
        raise ValueError("missing_office_member")
    return members


def check_stdlib(archive):
    """Check names, types, nested containers and CRCs even for the separately pinned engine."""
    for entry in _safe_entries(archive):
        if entry.is_dir() and entry.file_size == 0:
            continue
        name = entry.filename
        if name not in _STDLIB_EXTRA and not re.fullmatch(r"(?:[\w-]+/)*\w+\.py", name, re.ASCII):
            raise ValueError("unapproved_stdlib_member")
        data = archive.read(entry)
        if len(data) != entry.file_size or data.startswith(b"\x1f\x8b") or zipfile.is_zipfile(BytesIO(data)):
            raise ValueError("invalid_stdlib_content")


def pack_office(contents):
    """Store source bytes only, without host paths, mtimes, umask, ZIP extras or directory records."""
    packed = BytesIO()
    with zipfile.ZipFile(packed, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=7) as archive:
        for name in sorted(contents):
            item = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(item, contents[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=7)
    return packed.getvalue()
