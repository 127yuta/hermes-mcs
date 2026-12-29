#!/usr/bin/env python3
"""Measure the import structure of mcs/ and print it as deterministic JSON.

Imports are read from the AST only; no mcs/ module is ever imported. Each
edge is a unique (importer, imported) pair within one of three kinds:

- top_level: runs while the module is being imported (includes module-level
  if/try blocks, class bodies and ``if __name__ == "__main__":`` blocks)
- deferred: inside a function body
- type_checking: inside ``if TYPE_CHECKING:`` (never runs)

Only a cycle of top_level edges can bite at start-up; a component that needs
deferred edges describes coupling, not an import-time cycle. Dynamic imports
(importlib.import_module) are not measured.

Run: ``python3 ci/import_graph.py [--check-cycles]``. With --check-cycles,
exit 1 on any top-level cycle or growth of the largest runtime component.
Stdlib only, offline.
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_BLOCKS = ("body", "handlers", "orelse", "finalbody", "cases")
KINDS = ("top_level", "deferred", "type_checking")
# v1.5.3 (25207197b). Lower this as coupled modules are separated.
MAX_RUNTIME_COMPONENT = 723


def find_modules(package: Path) -> dict[str, Path]:
    """Map each flat module name to its file, under the same roots as _mcs_path."""
    modules: dict[str, Path] = {}
    for path in sorted(package.rglob("*.py")):
        parts = path.relative_to(package).parts
        if any(p.startswith((".", "_")) for p in parts[:-1]) or parts[:2] in (("extract", "v2"), ("extract", "v3")):
            continue
        if path.name == "__init__.py":
            continue
        if path.stem in modules:
            raise ValueError(f"duplicate module name {path.stem}: {modules[path.stem]} and {path}")
        modules[path.stem] = path
    return modules


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"
            or isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def iter_imports(node: ast.AST, kind: str = "top_level"):
    """Yield (kind, import statement) for every import below node."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield kind, node
    elif isinstance(node, ast.If) and _is_type_checking(node.test):
        for child in node.body:
            yield from iter_imports(child, "type_checking")
        for child in node.orelse:
            yield from iter_imports(child, kind)
    else:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and kind == "top_level":
            kind = "deferred"
        # Statements only sit in these lists (match cases and except handlers
        # included), so expressions are never walked.
        for field in _BLOCKS:
            for child in getattr(node, field, ()):
                yield from iter_imports(child, kind)


def _resolve(name: str, modules: dict[str, Path], packages: set[str]) -> str | None:
    """Resolve a flat or dotted name; a dotted name outside mcs/ (adapters.x.y) is not ours."""
    head, _, rest = name.partition(".")
    if rest and head not in packages:
        return None
    tail = name.rpartition(".")[2]
    return tail if tail in modules else None


def imported_modules(node: ast.Import | ast.ImportFrom, modules: dict[str, Path], packages: set[str]) -> set[str]:
    """Return the mcs/ modules one import statement names."""
    if isinstance(node, ast.Import):
        found = {_resolve(alias.name, modules, packages) for alias in node.names}
    else:
        base = ".".join(filter(None, ("mcs" if node.level else "", node.module)))
        if "." in base:
            # A dotted base is a package path, so the imported names are its modules:
            # "from mcs.extract import attachment_ocr" means attachment_ocr, never an
            # unrelated flat module that happens to be named extract.
            found = {_resolve(f"{base}.{alias.name}", modules, packages) for alias in node.names}
            if found == {None}:
                found = {_resolve(base, modules, packages)}
        else:
            found = {_resolve(base, modules, packages)}
            if found == {None}:   # from mcs.core import ledger
                found = {_resolve(f"{base}.{alias.name}", modules, packages) for alias in node.names}
    return {name for name in found if name}


def build_edges(package: Path, modules: dict[str, Path]) -> dict[str, set[tuple[str, str]]]:
    """Collect the unique edges of each kind, without self edges."""
    packages = {"mcs"} | {p.name for p in package.iterdir() if p.is_dir()}
    edges: dict[str, set[tuple[str, str]]] = {kind: set() for kind in KINDS}
    for source, path in modules.items():
        for kind, node in iter_imports(ast.parse(path.read_bytes(), str(path))):
            edges[kind].update((source, target) for target in imported_modules(node, modules, packages)
                               if target != source)
    return edges


def find_cycles(edges: set[tuple[str, str]]) -> list[list[str]]:
    """Return strongly connected components of two or more modules, largest first."""
    graph: dict[str, list[str]] = {}
    for source, target in sorted(edges):
        graph.setdefault(source, []).append(target)
        graph.setdefault(target, [])
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles = []
    # Tarjan with an explicit stack: the deferred graph is deep enough to
    # make recursion depth a concern.
    for start in graph:
        if start in index:
            continue
        work = [(start, iter(graph[start]))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while work:
            node, targets = work[-1]
            for target in targets:
                if target not in index:
                    index[target] = low[target] = len(index)
                    stack.append(target)
                    on_stack.add(target)
                    work.append((target, iter(graph[target])))
                    break
                if target in on_stack:
                    low[node] = min(low[node], index[target])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    at = stack.index(node)
                    members, stack[at:] = stack[at:], []
                    on_stack.difference_update(members)
                    if len(members) > 1:
                        cycles.append(sorted(members))
    return sorted(cycles, key=lambda members: (-len(members), members))


def _ranking(names, top: int) -> list[dict]:
    ranked = sorted(Counter(names).items(), key=lambda item: (-item[1], item[0]))
    return [{"module": name, "count": count} for name, count in ranked[:top]]


def measure(package: Path, top: int = 20) -> dict:
    """Build the whole report for one package tree."""
    modules = find_modules(package)
    edges = build_edges(package, modules)
    runtime = edges["top_level"] | edges["deferred"]

    def region(name: str) -> str:
        parts = modules[name].relative_to(package).parts
        return parts[0] if len(parts) > 1 else "(root)"

    def runtime_kinds(edge: tuple[str, str]) -> list[str]:
        return [kind for kind in ("top_level", "deferred") if edge in edges[kind]]

    regions = {kind: Counter((region(a), region(b)) for a, b in edges[kind]) for kind in KINDS}
    pairs = sorted(set().union(*regions.values()))
    top_cycles = find_cycles(edges["top_level"])
    sizes = Counter(len(members) for members in find_cycles(runtime))
    # Modules in no cycle are components of size 1.
    sizes[1] = len(modules) - sum(size * count for size, count in sizes.items())
    return {
        "module_count": len(modules),
        "edge_counts": {**{kind: len(edges[kind]) for kind in KINDS},
                        "top_level_or_deferred": len(runtime),
                        "all": len(runtime | edges["type_checking"])},
        "top_level_cycles": [{"size": len(members), "members": members} for members in top_cycles],
        "scc_sizes_with_deferred": [{"size": size, "count": sizes[size]}
                                    for size in sorted(sizes, reverse=True) if sizes[size]],
        "mutual_imports": [{"modules": [a, b], "forward": runtime_kinds((a, b)), "backward": runtime_kinds((b, a))}
                           for a, b in sorted(runtime) if a < b and (b, a) in runtime],
        "core_outbound_edges": [{"from": a, "to": b, "region": region(b), "kinds": runtime_kinds((a, b))}
                                for a, b in sorted(runtime)
                                if region(a) == "core" and region(b) not in ("core", "(root)")],
        "fan_in": _ranking((b for _, b in runtime), top),
        "fan_out": _ranking((a for a, _ in runtime), top),
        "region_edges": [{"from": a, "to": b, **{kind: regions[kind][a, b] for kind in KINDS}}
                         for a, b in pairs if a != b],
    }


def main(argv: list[str] | None = None) -> int:
    """Print the report and optionally enforce the startup and runtime cycle limits."""
    parser = argparse.ArgumentParser(description="Measure the import structure of mcs/ as JSON.")
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout whose mcs/ is measured")
    parser.add_argument("--top", type=int, default=20, help="entries in the fan-in/fan-out rankings")
    parser.add_argument("--check-cycles", action="store_true",
                        help="fail on startup cycles or growth of the largest component including deferred imports")
    args = parser.parse_args(argv)
    package = args.root / "mcs"
    if not package.is_dir():
        parser.error(f"no mcs/ directory under {args.root}")
    report = measure(package, args.top)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.check_cycles:
        return 0
    for cycle in report["top_level_cycles"]:
        print("top-level import cycle: " + ", ".join(cycle["members"]), file=sys.stderr)
    largest = max((row["size"] for row in report["scc_sizes_with_deferred"]), default=0)
    if largest > MAX_RUNTIME_COMPONENT:
        print(f"largest import component including deferred imports: {largest} exceeds {MAX_RUNTIME_COMPONENT}",
              file=sys.stderr)
        return 1
    return 1 if report["top_level_cycles"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
