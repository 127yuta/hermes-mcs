"""Classify a cumulative PR diff for care-board checks only, independently of the main CI gates."""
from collections.abc import Iterable, Mapping


_LEVELS = ("skip", "smoke", "map", "generator")
_APP_DIRS = tuple(f"mcs/{name}/" for name in (
    "core", "export", "extract", "homecare", "ingest", "llm", "medications", "notify",
    "ops", "patients", "semantic", "signals", "stamps", "views",
)) + ("adapters/common/",)
_APP_SUFFIXES = (".py", ".js", ".css", ".html", ".png", ".svg", ".json", ".sql", ".db", ".sqlite", ".sqlite3")
_GENERATOR = "scripts/development/careboard_demo/"
# The manual build and its installation examples also read these files outside the chapters.
_MANUAL_INPUTS = frozenset({
    "CHANGELOG.md", "README.md", "SECURITY.md",
    "docs/guides/AGENT_START.md", "docs/guides/EASY_SETUP.md", "docs/guides/INSTALLATION.md",
    "docs/guides/LOCAL_AGENT_INSTALL.md", "docs/guides/LOCAL_CHAT.md",
    "docs/guides/SETUP_AGENT.md", "docs/guides/UPGRADE_AGENT.md",
})
_SEED = "scripts/development/local_chat_demo.py"
_DEPENDENCIES = ("resources/rx-usage/", "resources/rx-products/")
_CI = (".github/workflows/", ".github/actions/", "ci/", "tests/meta/test_careboard_", "tests/meta/careboard_")


def _document(path):
    # A conservative subset of ci/ci_scope.py:is_doc_path. This check has no draft,
    # deletion or main-branch policy. A renamed input is still present as its old path.
    if "/" not in path:
        return path.endswith(".md") or path == "LICENSE"
    return ((path.startswith("docs/") and path.endswith((".md", ".png", ".svg", ".jpg", ".jpeg")))
            or (path.startswith("changes/") and path.endswith((".json", ".md")))
            or (path.startswith(".github/ISSUE_TEMPLATE/") and path.endswith((".yml", ".yaml", ".md"))))


def _map_input(path, filename):
    # Match whole tokens. drug_map, processing_route and the document/audio HTTP
    # routes are unrelated to road data. Include map migrations and dedicated UI.
    if not path.startswith(("mcs/homecare/", "mcs/views/local_chat/")):
        return False
    stem = filename.partition(".")[0]
    return (stem == "pharmacy_routes"
            or bool(set(stem.split("_")) & {"map", "osm", "roads", "route", "locations", "travel"}))


def _change(path):
    if (not isinstance(path, str) or not path.isprintable() or path != path.strip() or "\\" in path
            or any(part in ("", ".", "..") for part in path.split("/"))):
        return "generator", "invalid diff path"
    if path.startswith(_GENERATOR) and path.endswith(".md"):
        return "skip", "documentation only"  # never packed: the notices and licences are text files
    if path.startswith(_GENERATOR) or path == _SEED:
        return "generator", "generator or synthetic data changed"
    if path.startswith(_CI):
        return "generator", "CI or care-board checks changed"
    filename = path.rpartition("/")[2]
    if (path.startswith(_DEPENDENCIES) or filename.endswith(".lock")
            or filename in ("package.json", "package-lock.json", "pyproject.toml", "requirements.txt")):
        return "generator", "runtime dependency or lock changed"
    if (path in _MANUAL_INPUTS or path.startswith("docs/guides/manual/")
            or (path.startswith("docs/screenshots/careboard/") and filename.endswith(".png"))):
        return "smoke", "manual source changed"
    if _document(path):
        return "skip", "documentation only"
    if path.startswith(("tests/views/", "tests/homecare/", "tests/core/", "tests/adapters/")) and path.endswith(
            (".py", ".js", ".mjs", ".css", ".html", ".sql")):
        # A regression test accompanying a UI fix must not request a regional download.
        return "smoke", "application tests changed"
    if path.startswith(_APP_DIRS) and path.endswith(_APP_SUFFIXES):
        if _map_input(path, filename):
            return "map", "road, map or visit routing changed"
        return "smoke", "application or shared adapter changed"
    return "generator", "unclassified input"


def select_with_reason(paths: Iterable[str] | None, *, full: bool = False) -> tuple[str, str]:
    """Return a level and a fixed summary reason. Never echo filenames into action outputs."""
    if full is not False:
        return "generator", "full coverage requested"
    if paths is None or isinstance(paths, (str, bytes, bytearray, Mapping)):
        return "generator", "diff unavailable or malformed"
    try:
        return max((_change(path) for path in paths), key=lambda item: _LEVELS.index(item[0]),
                   default=("skip", "empty cumulative diff"))
    except (TypeError, ValueError, OSError, RuntimeError):
        return "generator", "diff unavailable or malformed"


def select(paths: Iterable[str] | None, *, full: bool = False) -> str:
    """Choose skip, smoke (small map), map (real map), or generator (also the stable release)."""
    return select_with_reason(paths, full=full)[0]
