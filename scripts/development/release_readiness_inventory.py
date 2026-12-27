"""Compare fixed release revisions and identify work that needs fresh evidence."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import sys

import release_readiness_git as git

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mcs/ops"))
try:
    import release_owner_source as owner
finally:
    sys.path.pop(0)
sys.path.insert(0, str(ROOT / "ci"))
try:
    import ci_scope
finally:
    sys.path.pop(0)

PINS = ("previous_release_sha", "production_before_sha", "candidate_sha", "production_verified_sha",
        "merged_sha", "release_sha", "published_sha")
DEV_DOC = "docs/development/DEVELOPMENT.md"
# The HTML originals listed in docs/assets/diagrams/README.md. Never infer
# reviewed paths from the candidate's own documentation or a suffix alone.
DIAGRAM_SOURCES = frozenset(f"docs/assets/diagrams/{name}.html" for name in (
    "analytics-overview", "flow-journey", "flow-network", "flow-overview", "flow-pipeline",
    "flow-signals", "flow-timeline", "notification-flow", "runtime-topology",
))
_GENERATED = re.compile(rb"<!-- BEGIN GENERATED:(modules|cli|stats|signals) -->.*?<!-- END GENERATED:\1 -->", re.S)
# These select extra reviews; they never grant acceptance or replace the full audit.
FOCUS = {
    "patient_identity": r"patient|identity|person_|matching|patient_switch",
    "prescriptions": r"pharmacy|medication|prescription|drug_|rx_",
    "model": r"llm|semantic|model|provider|inference|context|extract",
    "notification": r"notify|notification|delivery|stamp|acknowledg|mark_read",
    "map": r"map|geo|route|tile",
    "frontend": r"local_chat|frontend|workspace|careboard|\.([cm]?js|css|html|tsx)$",
    "database": r"migrations?/|ledger|schema|\.sql$|database|_store\.py",
    "outbound": r"cloud|send|provider|adapter|slack|discord|lineworks|jev|transport|outbound",
    "profession": r"homecare|pharmacy|profession|role|occupation",
    "updater": r"install|update|upgrade|recovery|rollback|deployment/",
}


def _generated_only(repo, old, new):
    def skeleton(sha):
        raw = git.blob(repo, sha, DEV_DOC)
        if (sorted(_GENERATED.findall(raw)) != [b"cli", b"modules", b"signals", b"stats"]
                or raw.count(b"BEGIN GENERATED:") != 4 or raw.count(b"END GENERATED:") != 4):
            raise ValueError("invalid_generated_blocks")
        return _GENERATED.sub(rb"<!-- GENERATED:\1 -->", raw)
    try:
        return skeleton(old) == skeleton(new) and git.tree(repo, old)[DEV_DOC][0] == git.tree(repo, new)[DEV_DOC][0]
    except ValueError:
        return False


def _category(path):
    if path == owner.MANIFEST_PATH:
        return "manifest"
    if path.startswith(("tests/", "integration/", "evaluation/")) or path == "conftest.py":
        return "tests"
    if "/migrations/" in path or path.endswith((".sql", "/ledger_schema.py", "/ledger_migrations.py")):
        return "migration"
    if (path.startswith((".github/", ".claude/", "deployment/", "ci/"))
            or path.endswith((".toml", ".lock", ".plist", ".yaml", ".yml", "requirements.txt", "package.json",
                              "package-lock.json", "_config.py", "_settings.py")) or path in {"install.sh", "Makefile", ".gitignore"}):
        return "configuration"
    if path.startswith(("docs/", "changes/")) and path.endswith((".md", ".png", ".svg", ".jpg", ".json", ".txt", ".csv")):
        return "documentation"
    if "/" not in path and path.endswith(".md"):
        return "documentation"
    if path.startswith(("mcs/", "adapters/", "mcs_standalone/", "hermes_plugin/", "lineworks_adapter/",
                        "scripts/", "resources/")):
        return "runtime"
    return "unclassified"


def classify(repo: Path, old: str, new: str) -> dict:
    paths = git.changed(repo, old, new)
    diagrams = paths & DIAGRAM_SOURCES
    if diagrams:
        for revision in (old, new):
            files = git.tree(repo, revision)
            diagrams = {path for path in diagrams if path in files and files[path][0] == "100644"}
    counts = Counter("documentation" if name in diagrams else _category(name) for name in paths)
    generated = paths == {DEV_DOC} and _generated_only(repo, old, new)
    if generated:
        counts = {"generated_document": 1}
    sources = sum(owner.source_path(name) for name in paths)
    needs = {task for task, pattern in FOCUS.items()
             if any(re.search(pattern, path.lower()) for path in paths if not path.startswith(("docs/", "changes/")))}
    if diagrams:
        needs.add("frontend")
    if generated:
        needs.add("generated_document")
    if "migration" in counts or "database" in needs:
        needs.update(("database", "recovery"))
    if "configuration" in counts:
        needs.add("install_compatibility")
    if sources or "manifest" in counts:
        needs.add("distribution")
    return {"from": old, "to": new, "files": len(paths), "categories": dict(sorted(counts.items())),
            "source_changes": sources, "extra_checks": sorted(needs), "reapply": old != new}


def _affected(repo, source, target, key):
    paths = git.changed(repo, source, target)
    if not paths:
        return False
    if key == "macos":
        changes = [("M", path) for path in paths]
        return ci_scope.classify_macos(changes, "full", set())[0] != "skip"
    if key in {"standalone-sdk", "hermes-integration", "incident-gates"}:
        return any(not ci_scope.is_doc_path(path) for path in paths)
    if key in FOCUS:
        delta = classify(repo, source, target)
        if set(delta["categories"]) & {"configuration", "unclassified", "migration"}:
            return True
        if key in delta["extra_checks"]:
            return True
        # Shared code and tests without a specific owner can affect every area.
        return any(not ci_scope.is_doc_path(path) and path != owner.MANIFEST_PATH and
                   not any(re.search(p, path.lower()) for p in FOCUS.values()) for path in paths)
    return True


def reuse_blockers(repo, previous, target, checks):
    """A reviewed reuse must belong to this release and still cover the changed files."""
    blockers = []
    for key, check in checks.items():
        if check.get("kind") != "reused":
            continue
        source = git.commit(repo, check["sha"])
        if (source == previous or not git.is_ancestor(repo, previous, source)
                or not git.is_ancestor(repo, source, target)):
            blockers.append("unrelated_evidence_" + key)
        elif _affected(repo, source, target, key):
            blockers.append("outdated_evidence_" + key)
    return blockers


def manifest_matches(repo: Path, sha: str) -> bool:
    """Check the owner policy against Git modes and bytes, not a possibly dirty checkout."""
    try:
        entries = git.tree(repo, sha)
        manifest = owner.validate_manifest(git.blob(repo, sha, owner.MANIFEST_PATH))
        paths = {path for path in entries if owner.source_path(path)}
        if paths != {row["path"] for row in manifest["files"]} or sum(entries[p][2] for p in paths) > owner.MAX_TOTAL_BYTES:
            return False
        data = git.blobs(repo, sha, paths)
        owner.declarations(data["mcs/ops/release_owner_source.py"], manifest)
        return all(entries[row["path"]][0] == row["mode"] and len(data[row["path"]]) <= owner.MAX_BYTES
                   and sha256(data[row["path"]]).hexdigest() == row["sha256"] for row in manifest["files"])
    except (KeyError, ValueError, owner.SourceError):
        return False


def inventory(repo: Path, pins: dict) -> dict:
    """Keep the overall audit, post-integration delta, and actual installed delta separate."""
    if set(pins) != set(PINS) or not pins.get("candidate_sha"):
        raise ValueError("missing_pins")
    for value in pins.values():
        if value is not None:
            git.commit(repo, value)
    previous, before, candidate, verified, merged, final, published = (pins[k] for k in PINS)
    checks, blockers = {}, []
    if previous:
        checks["overall"] = classify(repo, previous, candidate)
        if not git.is_ancestor(repo, previous, candidate):
            blockers.append("previous_not_ancestor")
    else:
        blockers.append("previous_unverified")
    if before:
        checks["installation"] = classify(repo, before, candidate)
        if not git.is_ancestor(repo, before, candidate):
            blockers.append("production_not_ancestor")
    if merged:
        if not git.is_ancestor(repo, candidate, merged):
            blockers.append("candidate_not_merged")
        checks["merge"] = classify(repo, candidate, merged)
    if final:
        if not merged or not git.is_ancestor(repo, merged, final):
            blockers.append("release_not_on_merged_history")
        if merged:
            checks["main_sync"] = classify(repo, merged, final)
        checks["integration"] = classify(repo, candidate, final)
        if verified:
            checks["production"] = classify(repo, verified, final)
        if verified != final:
            blockers.append("verify_final_in_production")
    if any(diff["categories"].get("unclassified") for diff in checks.values()):
        blockers.append("unclassified_release_change")
    if published and published != final:
        blockers.append("published_sha_mismatch")
    if not manifest_matches(repo, candidate):
        blockers.append("candidate_manifest")
    if final and final != candidate and not manifest_matches(repo, final):
        blockers.append("release_manifest")
    return {"comparisons": checks, "blockers": blockers}
