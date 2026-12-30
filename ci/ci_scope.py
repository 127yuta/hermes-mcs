#!/usr/bin/env python3
"""Decide how much of CI a pull request needs, and which tests a docs-only change runs.

The `scope` job of .github/workflows/ci.yml runs this only for pull_request
events; every other event (a vX.Y.Z tag, the weekly schedule, a manual run)
is "full" by a workflow expression and never reaches this script.

  full   a PR labelled full-ci, or one that changes anything outside the docs
         set, deletes or renames a document, or changes nothing
  draft  a draft PR without the full-ci label: no test job runs
  docs   a ready PR that only adds or edits documents: lint, hygiene and
         incident gates run, and pytest-linux runs doc_test_files()

A full PR also gets a macOS verdict: full when it changes the installer,
updater, service/launchd, native OCR, shell/deployment or CI ownership that
only pytest-macos exercises, otherwise skip. Ownership is explicit and new or
unknown paths stay full; Linux already runs the portable test suite.

The changed files are the first-parent diff of the pull_request merge commit
(HEAD^1..HEAD), so they are exactly what the PR adds to the current base.
That holds only for a two-parent merge whose second parent is the PR head
(MCS_CI_HEAD_SHA, when given); any other checkout is "full", since its
HEAD^1..HEAD would cover only the last commit of the branch.
Standard library only.
"""
import ast
from functools import cache
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata


ROOT = Path(__file__).resolve().parents[1]
MODES = ("full", "docs", "draft")
MACOS_MODES = ("full", "skip")
FULL_CI_LABEL = "full-ci"
# Only files that no code, gate or test consumes as data. Contract copies and
# READMEs under adapters/, mcs/, resources/, evaluation/, deployment/ and
# hermes_plugin/, and docs/ json/html/py/txt are read by code or checks.
DOC_SUFFIXES = (".md", ".png", ".svg", ".jpg", ".jpeg")
DOC_PREFIXES = ("changes/", ".github/ISSUE_TEMPLATE/")
# pytest-macos is not a second portable-suite run: pytest-linux already runs
# tests/meta and tests/ops. Keep macOS for the ownership that needs macOS
# semantics (installer/updater, launchd/services, shell/deployment, keychain,
# OCR sandboxes and the lane definition itself). Unknown roots are full below.
MACOS_NATIVE_PREFIXES = (
    ".github/",
    "ci/",
    "deployment/",
    "tests/meta/",
    "tests/ops/",
    "mcs/ops/update/",
    "mcs/ops/setup/",
    "mcs/ops/services/",
    "mcs/ops/sdc/",
    "mcs/ops/diagnostics/",
    "mcs/ops/backup/",
    "mcs/core/runtime/",
    "mcs/llm/transport/",
    "mcs_standalone/",
    "scripts/setup",
)
MACOS_NATIVE_FILES = {
    "install.sh",
    "Makefile",
    "pyproject.toml",
    "conftest.py",
    "tests/conftest.py",
    "adapters/common/paths.py",
    "adapters/lineworks/service.py",
    "adapters/sdc/keychain.py",
    "adapters/sdc/protocol.py",
    "adapters/sdc/release_auto_contract.py",
    "adapters/sdc/telemetry.py",
    "mcs/core/ledger.py",
    "mcs/core/maintenance.py",
    "mcs/core/mcs_util.py",
    "mcs/core/mcs_values.py",
    "mcs/core/quarantine_bootstrap.py",
    "mcs/core/run_log.py",
    "mcs/core/safe_io.py",
    "mcs/core/scheduled_jobs.py",
    "mcs/core/stats_math.py",
    "mcs/extract/attachment_ocr.py",
    "mcs/extract/attachment_ocr_ack.py",
    "mcs/extract/ocr_model_contract.py",
    "mcs/homecare/core/homecare_transcription_engine.py",
    "mcs/ingest/health_alert_text.py",
    "mcs/ingest/health_delivery.py",
    "mcs/ingest/health_recovery.py",
    "mcs/ingest/health_watch.py",
    "mcs/ingest/mcs_authentication.py",
    "mcs/ingest/run_check.py",
    "mcs/ingest/run_command_modes.py",
    "mcs/llm/admission/llm_availability.py",
    "mcs/llm/cloud_backlog_pool.py",
    "mcs/ops/install_options.py",
    "mcs/ops/install_venv_mark.py",
    "mcs/ops/mcs_backup.py",
    "mcs/ops/mcs_local_backup.py",
    "mcs/ops/mcs_ocr.py",
    "mcs/ops/mcs_repair.py",
    "mcs/ops/mcs_restore.py",
    "mcs/ops/mcs_setup.py",
    "mcs/ops/mcs_local_chat.py",
    "mcs/ops/mcs_update.py",
    "mcs/ops/ocr_failure_ack.py",
    "mcs/ops/owned_process.py",
    "mcs/ops/release_dependency_lock.py",
    "mcs/ops/run_log_install.py",
    "mcs/ops/sdc_keychain.py",
    "mcs/ops/sdc_restart_credential.py",
    "mcs/ops/sdc_restart_transport.py",
    "mcs/ops/local_chat/local_chat_model_runs.py",
    "mcs/ops/local_chat/local_chat_models.py",
    "mcs/ops/local_chat/local_chat_qr.py",
    "mcs/ops/local_chat/tailnet_client.py",
    "mcs/ops/local_chat/tailnet_https.py",
    "tests/extract/test_attachment_ocr.py",
    "tests/extract/test_attachment_ocr_migration.py",
    "tests/extract/test_attachment_ocr_occurrence.py",
    "tests/extract/test_attachment_ocr_rejection.py",
    "tests/extract/test_bugsweep_ocr_sandbox_profile.py",
    "scripts/install_local.py",
    "scripts/run_tests.sh",
    "scripts/development/ci_local.sh",
    "scripts/development/macos_ram_disk.sh",
}
MACOS_NATIVE_SUFFIXES = (".sh", ".plist")
# Known portable ownership. Native files/prefixes above win first; anything
# outside both lists is unknown and therefore keeps the full macOS lane.
MACOS_PORTABLE_PREFIXES = (
    "adapters/",
    "changes/",
    "docs/",
    "evaluation/",
    "hermes_plugin/",
    "integration/",
    "lineworks_adapter/",
    "mcs/",
    "resources/",
    "scripts/",
    "tests/",
)
MACOS_PORTABLE_FILES = {
    "AGENTS.md",
    "CHANGELOG.md",
    "CLAUDE.md",
    "LICENSE",
    "README.md",
    "REVIEW.md",
    "SECURITY.md",
}


def is_macos_native_path(path):
    """True when a repository-relative path owns behavior only pytest-macos exercises."""
    if path in MACOS_NATIVE_FILES or path.endswith(MACOS_NATIVE_SUFFIXES):
        return True
    if any(path.startswith(prefix) for prefix in MACOS_NATIVE_PREFIXES):
        return True
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and (name == "conftest.py" or name.endswith("_testkit.py"))


def is_macos_portable_path(path):
    """True when a path is known not to own macOS-specific behavior."""
    return path in MACOS_PORTABLE_FILES or any(path.startswith(prefix) for prefix in MACOS_PORTABLE_PREFIXES)


# A test that names one of these can be affected by a document change.
DOC_REFERENCE = re.compile(r"docs/|README|CHANGELOG|changes/|\.md\b")


def is_doc_path(path):
    """True when `path` (repository-relative, POSIX) is in the docs set."""
    if "/" not in path:
        return path.endswith(".md") or path.startswith("LICENSE")
    if path.startswith("docs/"):
        return path.endswith(DOC_SUFFIXES)
    return path.startswith(DOC_PREFIXES)


def parse_name_status(raw):
    """[(status, path)] from `git diff --name-status -z --no-renames` output (bytes)."""
    tokens = raw.decode("utf-8", "surrogateescape").split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    changes, position = [], 0
    while position < len(tokens):
        status = tokens[position]
        width = 2 if status[:1] in ("R", "C") else 1
        paths = tokens[position + 1:position + 1 + width]
        if not status or len(paths) != width:
            raise ValueError("unreadable git diff --name-status output")
        changes.extend((status, path) for path in paths)
        position += 1 + width
    return changes


def classify(changes, draft, labels):
    """Return (mode, reason) for a pull request."""
    if FULL_CI_LABEL in labels:
        return "full", f"labelled {FULL_CI_LABEL}"
    if draft:
        return "draft", f"draft pull request without the {FULL_CI_LABEL} label: tests not run"
    if not changes:
        return "full", "no changed files"
    for status, path in changes:
        if not is_doc_path(path):
            return "full", f"{path} is outside the docs set"
        if status[:1] in ("D", "R", "C"):
            return "full", f"{path} is deleted or renamed: a reference to it may break"
    return "docs", f"{len(changes)} changed files, all in the docs set: only document-related tests run"


def classify_macos(changes, mode, labels):
    """Return (macOS verdict, reason) for a pull request.

    The verdict is deliberately independent of the portable suite: a full PR
    whose changes cannot exercise macOS-specific ownership skips pytest-macos,
    while tags, weekly and manual runs never use this classifier.
    """
    if FULL_CI_LABEL in labels:
        return "full", f"labelled {FULL_CI_LABEL}"
    if mode != "full":
        return "skip", f"{mode} mode does not run pytest-macos"
    if not changes:
        return "full", "no changed files"
    for _status, path in changes:
        if is_macos_native_path(path):
            return "full", f"{path} is macOS-owned"
    for _status, path in changes:
        if not is_macos_portable_path(path):
            return "full", f"{path} has no portable macOS ownership"
    return "skip", "no macOS-owned files changed"


def _doc_imports(path, candidates=None):
    """Return imported names, or None if this file needs checking regardless of imports."""
    try:
        source = path.read_text(encoding="utf-8")
        if DOC_REFERENCE.search(source):
            return None
        if candidates is not None:
            # Python normalizes identifiers, but parsing normalized literals or comments can change the code.
            normalized = unicodedata.normalize("NFKC", source)
            if not any(name in normalized for name in candidates):
                return set()
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return None
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        modules = [alias.name for alias in node.names]  # includes 'from . import helper'
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
        for module in modules:
            parts = module.split(".")
            names.update((parts[0], parts[-1]))
    return names


def _doc_helpers(helpers):
    """Propagate document references back to all importers, including cycles and shared stems."""
    affected, importers = set(), {}
    for path in helpers:
        name = unicodedata.normalize("NFKC", path.stem)
        imports = _doc_imports(path)
        if imports is None:
            affected.add(name)
        else:
            for module in imports:
                importers.setdefault(module, set()).add(name)
    pending = list(affected)
    while pending:
        new = importers.get(pending.pop(), set()) - affected
        affected.update(new)
        pending.extend(new)
    return affected


def doc_test_files(root, targets):
    """Repository-relative test files a documentation change can affect.

    Include the repository checks in tests/meta by default. Synthetic
    installer tests follow the same reference rules as other suites:
    keep direct references, conftests and transitively imported helpers."""
    root = Path(root)
    tests, helpers = [], []
    for target in targets:
        for path in (root / target).rglob("*.py"):
            if path.name.startswith("test_") or path.name.endswith("_test.py"):
                tests.append(path)
            elif path.name != "conftest.py":
                helpers.append(path)
    affected = _doc_helpers(helpers)

    def uses_docs(path):
        imports = _doc_imports(path, affected)
        return imports is None or not affected.isdisjoint(imports)

    @cache
    def conftest_uses_docs(directory):
        path = root / directory / "conftest.py"
        try:
            path.lstat()  # Only an absent file is optional. A broken link is unreadable.
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return uses_docs(path)

    selected = []
    for path in sorted(tests):
        relative = path.relative_to(root)
        name = relative.as_posix()
        repository_check = name.startswith("tests/meta/") and not name.startswith("tests/meta/test_install_")
        if repository_check or any(conftest_uses_docs(parent) for parent in relative.parents) or uses_docs(path):
            selected.append(name)
    return selected


def _flag(name):
    value = os.environ.get(name)
    if value not in ("true", "false"):
        raise SystemExit(f"{name} must be true or false, got {value!r}")
    return value == "true"


def _labels():
    try:
        labels = json.loads(os.environ.get("MCS_CI_LABELS", ""))
    except ValueError:
        labels = None
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        raise SystemExit("MCS_CI_LABELS must be a JSON list of label names")
    return labels


def _append(variable, text):
    path = os.environ.get(variable)
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True, timeout=60).stdout


def merge_problem(parents, head_sha):
    """Why HEAD^1..HEAD is not the PR's change, or None when it is.

    `parents` is `git rev-list --parents -n 1 HEAD` split into SHAs (HEAD
    first); `head_sha` is the PR head the event names, or "" when unknown."""
    if len(parents) != 3:
        return f"HEAD has {len(parents) - 1} parents, not a pull_request merge commit"
    if head_sha and parents[2] != head_sha:
        return f"HEAD^2 {parents[2]} is not the pull request head {head_sha}"
    return None


def main(argv=None):
    if argv:
        raise SystemExit("usage: ci_scope.py (reads MCS_CI_DRAFT, MCS_CI_LABELS, MCS_CI_HEAD_SHA "
                         "and the checkout's HEAD^1..HEAD)")
    draft, labels = _flag("MCS_CI_DRAFT"), _labels()
    head_sha = os.environ.get("MCS_CI_HEAD_SHA", "").strip()
    problem = merge_problem(_git("rev-list", "--parents", "-n", "1", "HEAD").decode().split(), head_sha)
    if problem:
        changes, mode, reason = [], "full", f"{problem}: the changed files are unknown"
    else:
        changes = parse_name_status(_git("diff", "--name-status", "-z", "--no-renames", "HEAD^1", "HEAD"))
        mode, reason = classify(changes, draft, labels)
    macos, macos_reason = classify_macos(changes, mode, labels)
    print(f"mode={mode}: {reason}")
    print(f"macos={macos}: {macos_reason}")
    for status, path in changes:
        print(f"  {status}\t{path}")
    _append("GITHUB_OUTPUT", f"mode={mode}\nmacos={macos}\n")
    _append("GITHUB_STEP_SUMMARY", f"### CI scope: {mode}; macOS {macos}\n\n{reason}\n\nmacOS: {macos_reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
