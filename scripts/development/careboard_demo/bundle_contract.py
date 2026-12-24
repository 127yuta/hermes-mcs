"""Keep a deterministic /app archive and verify the distribution boundary before publication."""
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

from . import python_assets, ui_assets

LEGACY = json.loads(Path(__file__).with_name("artifact_files.json").read_text(encoding="utf-8"))
FIXED = {key: value for key, value in LEGACY.items() if key not in ("workspace.js", "workspace.css", "mcs-reactions.png")}
ENGINE_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "pyodide-lock.json", "python_stdlib.zip")
ROAD = "kitakyushu.sqlite.gz"
FORMAT = "office-v1"
TZ_FILES = frozenset((
    "tzdata/__init__.py", "tzdata/zoneinfo/__init__.py", "tzdata/zoneinfo/Asia/__init__.py",
    "tzdata/zoneinfo/Asia/Tokyo", "tzdata-2025.3.dist-info/licenses/LICENSE",
    "tzdata-2025.3.dist-info/licenses/licenses/LICENSE_APACHE",
))
_OFFICE_FILES = frozenset(("browser.py", "scenarios.py", "kitakyushu.tsv", *python_assets.DATA, *python_assets.DICTIONARIES))
_MAX_EXPANDED = 96 * 1024 * 1024
# Extra data and the platform-specific name shipped by the pinned Pyodide standard library.
_STDLIB_EXTRA = frozenset((
    "_sysconfigdata__emscripten_wasm32-emscripten.py",
    "site-packages/README.txt", "tomllib/mypy.ini", "_pyrepl/mypy.ini", "_pyodide/py.typed",
    "pyodide/py.typed", "ctypes/macholib/README.ctypes", "ctypes/macholib/fetch_macholib",
    "ctypes/macholib/fetch_macholib.bat",
))


def _office_group(name):
    if name == "fictional.db":
        return "seed"
    if name == "map.json":
        return "map_metadata"
    if name in TZ_FILES:
        return "runtime"
    if name in _OFFICE_FILES:
        return "application"
    if re.fullmatch(r"(?:mcs/(?:[A-Za-z0-9_]+/)*|adapters/common/)[A-Za-z_]\w*\.py", name, re.ASCII):
        return "application"
    path = PurePosixPath(name)
    if str(path.parent) in python_assets.MIGRATIONS and re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", path.name):
        return "application"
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


def office_members(archive, *, legacy=False):
    """Read every approved member with CRC checks. Nested containers have no place inside /app."""
    members = {}
    for entry in _safe_entries(archive):
        name = entry.filename
        group = _office_group(name)
        data = archive.read(entry)
        if (len(data) != entry.file_size or not data and name not in TZ_FILES
                or data.startswith((b"PK\x03\x04", b"\x1f\x8b")) or zipfile.is_zipfile(BytesIO(data))):
            raise ValueError("invalid_office_content")
        if group == "seed":
            from .synthetic_seed import verify_public_seed
            verify_public_seed(data, legacy=legacy)
        members[name] = sha256(data).hexdigest()
    required = {"map.json", "fictional.db", "browser.py", "scenarios.py", "kitakyushu.tsv"}
    if not required.issubset(members):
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


def write_office(path, contents):
    """Store source bytes only, without host paths, mtimes, umask, ZIP extras or directory records."""
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=7) as archive:
        for name in sorted(contents):
            _office_group(name)
            item = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(item, contents[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=7)
    with zipfile.ZipFile(path) as archive:
        return office_members(archive)


def public_types(ui):
    """The release may add its own static UI dependencies, never replace the loader, engine or data."""
    if not isinstance(ui, dict) or "workspace.js" not in ui:
        raise ValueError("missing_workspace")
    names = {name.casefold() for name in FIXED}
    for name, mime in ui.items():
        if not isinstance(name, str) or mime != ui_assets.media_type(name) or name.casefold() in names:
            raise ValueError("invalid_ui_manifest")
        names.add(name.casefold())
    if any(str(p) in names for name in names for p in PurePosixPath(name).parents):
        raise ValueError("ui_path_conflict")
    return FIXED | ui


def check_references(site, ui):
    """Recreate reachability from the finished page. Generated loader assets belong to FIXED."""
    pending, seen = {"index.html"}, set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for target in ui_assets.references(name, (site / name).read_bytes()):
            if name == "index.html" and target in ("demo.css", "demo.svg", "demo.js"):
                continue
            if target not in ui:
                raise ValueError("undeclared_ui_reference:" + name)
            pending.add(target)
    if seen != ui.keys() | {"index.html"}:
        raise ValueError("unreachable_ui_asset")


def fingerprints(files, members, ui):
    """Per-part identities are independent of the release label and archive metadata.

    The engine still unpacks one office.zip into /app. Do not also ship the seed as a top-level file.
    """
    groups = {key: {} for key in ("application", "seed", "map", "map_metadata", "runtime", "shell")}
    for name, digest in members.items():
        groups[_office_group(name)]["/app/" + name] = digest
    for name, digest in files.items():
        if name in ("office.zip", "version.json"):
            continue
        if name == ROAD:
            group = "map"
        elif name in ENGINE_FILES:
            group = "runtime"
        elif name in ui:
            group = "application"
        else:
            group = "shell"
        groups[group][name] = digest
    return {key: sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
            for key, values in groups.items()}


def describe(site, ui, members):
    """Check the exact file set before crossing the staging boundary."""
    names = public_types(ui)
    paths = [path for path in site.rglob("*") if path.is_symlink() or not path.is_dir()]
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError("invalid_site_entry")
    if {p.relative_to(site).as_posix() for p in paths} != names.keys() - {"version.json"}:
        raise ValueError("unexpected_site_contents")
    check_references(site, ui)
    files = {}
    for path in paths:
        with path.open("rb") as stream:
            files[path.relative_to(site).as_posix()] = file_digest(stream, "sha256").hexdigest()
    return {"format": FORMAT, "ui": ui, "hashes": fingerprints(files, members, ui)}
