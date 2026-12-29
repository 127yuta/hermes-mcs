"""The one place that decides where each part of the static demo lives and what identifies it."""
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

FORMAT = "site-v2"
# A page or script names its folder before the content digest is known. assemble() fills it in.
UNPLACED = "-"
UI, SHELL, WORKER = (f"assets/{role}/{UNPLACED}/" for role in ("ui", "shell", "worker"))
MANIFEST = f"assets/manifest/{UNPLACED}.json"
WASM = "pyodide.asm.wasm"
PACKED_WASM = WASM + ".gz"
FOLDERS = {
    "ui": None,  # follows the release's own references
    "shell": frozenset(("demo.js", "demo.css", "demo.svg")),
    "worker": frozenset(("worker.js", "asset_store.js", "request_gate.js", "operations.js")),
    "runtime": frozenset(("pyodide.mjs", "pyodide.asm.mjs", WASM, "pyodide-lock.json", "python_stdlib.zip")),
}
SUFFIXES = {"office": ".zip", "seed": ".sqlite.gz", "map": ".sqlite.gz"}
# Names a document-relative UI asset can never take.
RESERVED = frozenset(("index.html", "version.json", "notice.txt", "_headers", "_redirects", "assets"))
TYPES = {
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".png": "image/png", ".svg": "image/svg+xml", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif", ".ico": "image/vnd.microsoft.icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".html": "text/html", ".txt": "text/plain", ".json": "application/json", ".wasm": "application/wasm",
    ".zip": "application/zip", ".gz": "application/gzip",
}
WARNING_BYTES = 20 * 1024 * 1024
LIMIT_BYTES = 25 * 1024 * 1024
MAX_RULES, MAX_LINE = 100, 2000  # Cloudflare ignores rules and lines beyond these.
_KEEP = "Cache-Control: public, max-age=31536000, immutable"
_REVALIDATE = "Cache-Control: public, max-age=0, must-revalidate"
_PREVIEW_CACHE = "Cache-Control: private, no-store"
_NOINDEX = "X-Robots-Tag: noindex, nofollow"
_EVERYWHERE = (
    "Content-Security-Policy: frame-ancestors 'none'",
    "Cross-Origin-Opener-Policy: same-origin",
    "Cross-Origin-Resource-Policy: same-origin",
    "Permissions-Policy: camera=(), display-capture=(), geolocation=(), microphone=(), payment=(), usb=()",
    "Referrer-Policy: no-referrer",
    "X-Content-Type-Options: nosniff",
)
_WORKER_POLICY = ("! Content-Security-Policy",
                  "Content-Security-Policy: default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; "
                  "connect-src 'self'; frame-ancestors 'none'")
_DIGEST = "[0-9a-f]{64}"
_TAG = re.compile(r"HEAD|v[0-9]+\.[0-9]+\.[0-9]+")
_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*")
_ASSET = re.compile(rf"assets/(?:(ui|shell|worker|runtime)/({_DIGEST})/(.+)|(office|seed|map)/({_DIGEST})(\..+))")


class LayoutError(ValueError):
    """The message is a fixed code or a public asset name, safe to print."""


@dataclass
class Parts:
    """Everything a site is made of, before any address or digest is derived."""
    page: bytes
    top: dict[str, bytes]                 # NOTICE.txt and the document-relative UI assets
    folders: dict[str, dict[str, bytes]]  # role -> relative name -> bytes
    files: dict[str, bytes]               # role -> bytes
    region: dict
    release: dict = field(default_factory=dict)  # tag, commit, generator and an optional ci_only


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def media_type(name: str) -> str:
    return TYPES[PurePosixPath(name).suffix.lower()]


def folder_digest(files: dict[str, bytes]) -> str:
    return digest(canonical({name: digest(data) for name, data in files.items()}))


def site_digest(version: dict) -> str:
    """Identify what visitors receive, from version.json alone and regardless of its own release label."""
    return digest(canonical({"files": version["files"], "manifest": version["manifest"]}))


def _check(parts):
    if parts.folders.keys() != FOLDERS.keys() or parts.files.keys() != SUFFIXES.keys():
        raise LayoutError("roles")
    for role, names in FOLDERS.items():
        # Older sites contain the upstream file. Accept exactly one representation.
        if role == "runtime" and PACKED_WASM in parts.folders[role]:
            names = names - {WASM} | {PACKED_WASM}
        if (names is not None and parts.folders[role].keys() != names) or not parts.folders[role]:
            raise LayoutError("folder:" + role)
    if "NOTICE.txt" not in parts.top:
        raise LayoutError("notice")
    names = [n for n in parts.top if n != "NOTICE.txt"]
    if any(not _NAME.fullmatch(name) for name in (*names, *parts.folders["ui"])):
        raise LayoutError("asset_name")
    if any(name.split("/")[0].casefold() in RESERVED for name in names):
        raise LayoutError("reserved_name")
    release = parts.release
    generator = release.get("generator")
    if (not {"tag", "commit", "generator"} <= release.keys() <= {"tag", "commit", "generator", "ci_only"}
            or not isinstance(release["tag"], str) or not _TAG.fullmatch(release["tag"])
            or not isinstance(generator, dict) or generator.keys() != {"commit", "inputs"}
            or not _hex(release["commit"], 40) or not _hex(generator["commit"], 40) or not _hex(generator["inputs"], 64)
            or release.get("ci_only", "variant") not in ("synthetic_roads", "variant")):
        raise LayoutError("release")


def _hex(value, size):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{size}}}", value) is not None


def headers(paths, *, top=(), preview: bool = False) -> bytes:
    """Only existing, content-addressed files may be kept for a year, never a whole folder."""
    if preview:
        rules = {
            "/*": (*_EVERYWHERE, _PREVIEW_CACHE, _NOINDEX),
            "/": (_PREVIEW_CACHE, _NOINDEX),
        }
    else:
        rules = {"/*": _EVERYWHERE, "/": (_REVALIDATE + ", no-transform",), "/version.json": (_REVALIDATE,)}
        rules.update({"/" + name: (_REVALIDATE,) for name in sorted(top)})
    for path in paths:
        role, address = path.split("/")[1:3]
        policy = _WORKER_POLICY if role == "worker" else ()
        if preview:
            rule = f"/assets/{role}/{address}" + ("/*" if role in FOLDERS else "")
            rules[rule] = (_PREVIEW_CACHE, _NOINDEX, *policy)
        else:
            rules["/" + path] = (_KEEP, *policy)
    lines = [line for rule, values in rules.items() for line in (rule, *("  " + value for value in values))]
    if len(rules) > MAX_RULES or any(len(line) > MAX_LINE for line in lines):
        raise LayoutError("headers_limit")
    return ("\n".join(lines) + "\n").encode()


def _places(parts):
    digests = {role: folder_digest(files) for role, files in parts.folders.items()}
    digests |= {role: digest(data) for role, data in parts.files.items()}
    return digests


def render(parts: Parts, *, preview: bool = False) -> dict[str, bytes]:
    """Derive every published path and byte. Equal parts always give an equal site."""
    _check(parts)
    places = _places(parts)
    site, assets = {}, {}
    for role in (*FOLDERS, *SUFFIXES):
        folder = parts.folders[role] if role in FOLDERS else {SUFFIXES[role]: parts.files[role]}
        for name, data in sorted(folder.items()):
            path = f"assets/{role}/{places[role]}{'/' if role in FOLDERS else ''}{name}"
            site[path] = data
            assets[path] = {"role": role, "sha256": digest(data), "bytes": len(data), "type": media_type(path)}
    manifest = canonical({"format": FORMAT, "assets": assets, "map": parts.region}) + b"\n"
    address = f"assets/manifest/{digest(manifest)}.json"
    site[address] = manifest
    page = parts.page.replace(MANIFEST.encode(), address.encode())
    for folder, role in ((UI, "ui"), (SHELL, "shell"), (WORKER, "worker")):
        page = page.replace(folder.encode(), f"assets/{role}/{places[role]}/".encode())
    top = {**parts.top, "index.html": page, "_headers": headers(site, top=parts.top, preview=preview)}
    version = {"format": FORMAT, **parts.release, "manifest": address, "map": parts.region,
               "files": {name: digest(data) for name, data in top.items()}}
    return {**site, **top, "version.json": canonical(version) + b"\n"}


def assemble(parts: Parts, output: Path, *, preview: bool = False) -> None:
    """Write a new site. Never add to or overwrite an existing one."""
    site = render(parts, preview=preview)
    output.mkdir(parents=True)
    for name, data in site.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)


def _load(site, name):
    path = site / name
    if any(p.is_symlink() for p in (path, *path.parents[:name.count("/")])) or not path.is_file():
        raise LayoutError("missing:" + name)
    return path.read_bytes()


def _record(data, keys):
    # Digests bind the exact bytes, so an equal value in another spelling is a different file.
    try:
        value = json.loads(data)
        exact = isinstance(value, dict) and canonical(value) + b"\n" == data
    except (ValueError, RecursionError):
        exact = False
    if not exact or not keys <= value.keys() or value["format"] != FORMAT:
        raise LayoutError("record")
    return value


def read_version(data: bytes) -> dict:
    version = _record(data, {"format", "tag", "commit", "generator", "manifest", "files", "map"})
    if (not isinstance(version["manifest"], str) or not isinstance(version["files"], dict)
            or not re.fullmatch(rf"assets/manifest/{_DIGEST}\.json", version["manifest"])):
        raise LayoutError("version")
    return version


def read(site: Path) -> Parts:
    """Take a written site apart by its own records. render() of the result shows any other difference."""
    version = read_version(_load(site, "version.json"))
    manifest = _record(_load(site, version["manifest"]), {"format", "assets", "map"})
    if not isinstance(manifest["assets"], dict):
        raise LayoutError("manifest")
    folders, files, places = {role: {} for role in FOLDERS}, {}, {}
    for path in manifest["assets"]:
        match = _ASSET.fullmatch(path)
        if not match or not _NAME.fullmatch(path):
            raise LayoutError("asset_path")
        folder, folder_place, name, single, place, suffix = match.groups()
        role = folder or single
        if places.setdefault(role, place or folder_place) != (place or folder_place) or (
                single and suffix != SUFFIXES[single]):
            raise LayoutError("role:" + role)
        data = _load(site, path)
        if folder:
            folders[role][name] = data
        else:
            files[role] = data
    top = {}
    for name in version["files"]:
        if name != "_headers" and not _NAME.fullmatch(name):
            raise LayoutError("asset_name")
        top[name] = _load(site, name)
    if "index.html" not in top or not {"ui", "shell", "worker"} <= places.keys():
        raise LayoutError("page")
    page = top.pop("index.html").replace(version["manifest"].encode(), MANIFEST.encode())
    for folder, role in ((UI, "ui"), (SHELL, "shell"), (WORKER, "worker")):
        page = page.replace(f"assets/{role}/{places[role]}/".encode(), folder.encode())
    top.pop("_headers", None)
    release = {k: v for k, v in version.items() if k not in ("format", "manifest", "files", "map")}
    return Parts(page, top, folders, files, manifest["map"], release)


# Reports, checks and the delivery itself can change without changing what the generator makes.
_NOT_INPUTS = ("*.md", "*.test.mjs", "ci_*.py", "measure_*", "acceptance.py", "*_check.mjs", "smoke.mjs", "exercise.mjs",
               "site_server.mjs", "site.mjs", "site_variant.py", "cloudflare/*")


def generator_inputs(repo: Path, commit: str) -> str:
    """Summarize the committed generator, so an unrelated change on main does not look like a new demo."""
    demo = "scripts/development/careboard_demo/"
    listing = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", "--full-tree", commit, "--", demo, "ci/local_chat_script_manifest.py"], cwd=repo)
    rows = []
    for entry in filter(None, listing.decode().split("\0")):
        attributes, path = entry.split("\t", 1)
        mode, _, blob = attributes.split()
        name = path.removeprefix(demo)
        if name == "cloudflare/cloudflare.config.ts" or not any(fnmatchcase(name, skip) for skip in _NOT_INPUTS):
            rows.append((mode, blob, path))
    return digest(canonical(rows))
