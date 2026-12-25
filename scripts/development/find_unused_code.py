#!/usr/bin/env python3
"""List top-level definitions and modules that no production source references, as removal candidates."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import contextlib
import gc
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
# Runtime sources: a reference from any of these keeps a definition alive.
PRODUCTION = ("mcs", "adapters", "hermes_plugin", "lineworks_adapter", "mcs_standalone", "ci", "scripts", "deployment")
TEST = ("tests", "integration", "evaluation", "conftest.py")
# Non-Python files that name modules, entry points or functions (plists, shell, JSON contracts).
TEXT_SUFFIXES = {".sh", ".plist", ".json", ".toml", ".txt", ".cfg", ".ini", ".yml", ".yaml", ".service"}
TEXT_NAMES = {"Makefile", "install.sh"}
# File inventories whose path column names every tracked source; a listed path is not a reference.
INVENTORIES = {"deployment/sdc-release-owner.json"}
# The root conftest.py is the CI test harness and loads ci/ helpers by file path (ci/pytest_shards.py);
# its references keep those helpers alive like a production reference does.
HARNESS = {"conftest.py"}
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Names the interpreter or a framework calls without a textual reference.
IMPLICIT = {"main", "register", "setup", "teardown"}


def working_tree_files(*roots):
    """Tracked and untracked (non-ignored) files under the given roots, as the working tree has them.

    Removal candidates are a working-tree question: a reference written in a new
    file that is not staged yet still keeps a definition alive. Without --others
    the scan would report such definitions as unreferenced.
    """
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", *roots],
                         cwd=ROOT, check=True, capture_output=True).stdout
    return [ROOT / p for p in out.decode().split("\0") if p]


def _area(path):
    first = path.relative_to(ROOT).parts[0]
    if first in PRODUCTION or first == ".github" or (path.name in TEXT_NAMES and first == path.name):
        return "production"
    if first in TEST:
        return "test"
    return None


def _definitions(tree):
    """Top-level functions/classes and public class methods of one module."""
    found = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.append((node.name, node.lineno, "class" if isinstance(node, ast.ClassDef) else "function"))
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and not (item.name.startswith("__") and item.name.endswith("__"))):
                        found.append((f"{node.name}.{item.name}", item.lineno, "method"))
    return found


# Decorators that only change how a definition behaves; the definition is still reached by name.
_PLAIN_DECORATORS = frozenset({"dataclass", "staticmethod", "classmethod", "property", "cached_property",
                               "contextmanager", "lru_cache", "cache", "wraps", "total_ordering"})


def _decorator_name(node):
    node = node.func if isinstance(node, ast.Call) else node
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)


def walk(tree):
    """Every node of ``tree`` like ast.walk, in unspecified order and without its per-node generators."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        for value in node.__dict__.values():
            if isinstance(value, ast.AST):
                stack.append(value)
            elif isinstance(value, list):
                stack.extend([item for item in value if isinstance(item, ast.AST)])


@contextlib.contextmanager
def gc_paused():
    """Pause the cyclic collector: syntax trees hold no cycles, and traversing them is most of its cost."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


def _decorated(tree):
    """Names registered through a decorator are reached by the registry, not by name."""
    names = set()
    for node in walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and any(_decorator_name(d) not in _PLAIN_DECORATORS for d in node.decorator_list)):
            names.add(node.name)
    return names


def _python_words(tree):
    """Every identifier and identifier-like string used by a module, minus its own def names."""
    words = []
    for node in walk(tree):
        if isinstance(node, ast.Name):
            words.append(node.id)
        elif isinstance(node, ast.Attribute):
            words.append(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                words.extend(alias.name.split("."))
            if isinstance(node, ast.ImportFrom) and node.module:
                words.extend(node.module.split("."))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 4096:
            words.extend(_WORD.findall(node.value))
        elif isinstance(node, ast.keyword) and node.arg:
            words.append(node.arg)
    return Counter(words)


def scan(roots=None, observe=None):
    """Removal candidates. ``observe(path, tree)`` sees every parsed module once (tree None: unreadable),
    so a caller that needs the same trees does not parse the files again."""
    with gc_paused():
        return _scan(roots, observe)


def _scan(roots, observe):
    files = [p for p in working_tree_files() if p.is_file() and _area(p)
             and p.relative_to(ROOT).as_posix() not in INVENTORIES]
    # production path -> what the report needs from its tree; keeping the trees themselves alive would
    # hold every syntax tree of the repository in memory at once
    modules = {}
    usage = {"production": Counter(), "test": Counter()}
    for path in files:
        area = _area(path)
        counted = "production" if path.relative_to(ROOT).as_posix() in HARNESS else area
        if path.suffix == ".py":
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (SyntaxError, UnicodeDecodeError):
                if observe:
                    observe(path, None)
                continue
            if observe:
                observe(path, tree)
            words = _python_words(tree)
            usage[counted].update(words)
            rel = path.relative_to(ROOT).as_posix()
            if area == "production" and (not roots or any(rel.startswith(r) for r in roots)):
                modules[path] = (words, _decorated(tree), _dunder_all(tree), _definitions(tree), _is_entry_point(tree))
        elif path.suffix in TEXT_SUFFIXES or path.name in TEXT_NAMES:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            usage[counted].update(_WORD.findall(text))
    candidates = []
    for path, (local, decorated, exported, definitions, entry_point) in sorted(modules.items()):
        rel = path.relative_to(ROOT).as_posix()
        if roots and not any(rel.startswith(r) for r in roots):
            continue
        for name, line, kind in definitions:
            leaf = name.rsplit(".", 1)[-1]
            if leaf in IMPLICIT or leaf in decorated or leaf in exported or leaf.startswith("test_"):
                continue
            # A module's own definition counts once as a Name in its def; ast.Name never sees a def
            # statement, so any local hit is a real use inside the module.
            outside = usage["production"][leaf] - local.get(leaf, 0)
            if local.get(leaf, 0) or outside > 0:
                continue
            candidates.append({"path": rel, "line": line, "name": name, "kind": kind,
                               "test_references": usage["test"][leaf]})
        if path.name != "__init__.py" and path.stem not in IMPLICIT:
            stem = path.stem
            outside = usage["production"][stem] - local.get(stem, 0)
            if outside <= 0 and not entry_point:
                candidates.append({"path": rel, "line": 1, "name": stem, "kind": "module",
                                   "test_references": usage["test"][stem]})
    return candidates


def _dunder_all(tree):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
            try:
                return set(ast.literal_eval(node.value))
            except ValueError:
                return set()
    return set()


def _is_entry_point(tree):
    for node in tree.body:
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__"):
            return True
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", help="limit the report to these repository-relative prefixes")
    parser.add_argument("--json", action="store_true", help="print the candidates as JSON")
    args = parser.parse_args(argv)
    found = scan(args.roots)
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
    else:
        for item in found:
            tests = f" (tests: {item['test_references']})" if item["test_references"] else ""
            print(f"{item['path']}:{item['line']}: {item['kind']} {item['name']}{tests}")
        print(f"{len(found)} candidates", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
