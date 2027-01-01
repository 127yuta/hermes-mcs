"""Detect new literal layout dimensions in the frontend CSS relative to a base revision.

Existing exceptional values are grandfathered. This is a diff guard, not a CSS parser
or a replacement for reviewing JS/HTML, geometry, token definitions and rendered UI.
"""
from __future__ import annotations

import argparse
import re
import subprocess
from collections import Counter
from pathlib import Path

FRONTEND = "mcs/views/local_chat"
COMMENTS = re.compile(r"/\*.*?\*/", re.S)
DECL = re.compile(r"(?:^|[;{])\s*([\w-]+)\s*:\s*([^;{}]+)", re.M)
DIMENSION = re.compile(r"(?<![\w-])-?(?:\d*\.\d+|\d+)(?:px|rem|em|pt)\b", re.I)
PROPERTIES = re.compile(
    r"^(?:(?:margin|padding|border-radius|gap|inset)(?:-[\w-]+)?|"
    r"row-gap|column-gap|border-(?:top|bottom)-(?:left|right)-radius|"
    r"font-size|(?:min-|max-)?(?:width|height|inline-size|block-size))$"
)


def literals(css: str) -> Counter[tuple[str, str]]:
    result: Counter[tuple[str, str]] = Counter()
    css = COMMENTS.sub("", css)
    # Keep separators available for the next match; do not consume the semicolon.
    for prop, value in DECL.findall(css):
        if PROPERTIES.fullmatch(prop):
            for dimension in DIMENSION.findall(value):
                result[(prop, dimension)] += 1
    return result


def introduced(before: str, after: str) -> Counter[tuple[str, str]]:
    return literals(after) - literals(before)


def net_introduced(befores: list[str], afters: list[str]) -> Counter[tuple[str, str]]:
    """Net-new literal uses across the frontend, so moving a rule between CSS files is not a new dimension."""
    before_total: Counter[tuple[str, str]] = Counter()
    after_total: Counter[tuple[str, str]] = Counter()
    for css in befores:
        before_total += literals(css)
    for css in afters:
        after_total += literals(css)
    return after_total - before_total


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Revision for unchanged legacy CSS.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    base = git(root, "rev-parse", "--verify", f"{args.base}^{{commit}}").strip()
    paths = set(git(root, "ls-tree", "-r", "--name-only", base, "--", FRONTEND).splitlines())
    design = (root / "DESIGN.md").read_text(encoding="utf-8")
    findings: list[str] = []
    current = sorted((root / FRONTEND).rglob("*.css"))
    befores, afters, increased = [], [], {}
    for path in current:
        rel = path.relative_to(root).as_posix()
        before = git(root, "show", f"{base}:{rel}") if rel in paths else ""
        after = path.read_text(encoding="utf-8")
        befores.append(before)
        afters.append(after)
        for key, count in introduced(before, after).items():
            increased.setdefault(key, []).append((rel, count))
        new_tokens = set(re.findall(r"(--(?:space-|size-|radius-|type-)[\w-]+)\s*:", after))
        new_tokens -= set(re.findall(r"(--(?:space-|size-|radius-|type-)[\w-]+)\s*:", before))
        for token in sorted(new_tokens):
            if rel != f"{FRONTEND}/style.css" or f"`{token}`" not in design:
                findings.append(f"{rel}: undocumented or noncanonical token {token}")
    # Base-only files count as removed uses. A literal moved to another stylesheet then has no net increase,
    # while a genuinely new or repeated literal still does.
    for rel in sorted(paths - {path.relative_to(root).as_posix() for path in current}):
        if rel.endswith(".css"):
            befores.append(git(root, "show", f"{base}:{rel}"))
    for (prop, value), count in sorted(net_introduced(befores, afters).items()):
        places = ", ".join(f"{rel} +{local}" for rel, local in increased.get((prop, value), []))
        findings.append(f"{places or FRONTEND}: net +{count} {prop}: {value}")
    if findings:
        print("\n".join(findings))
        print("Use an existing token, or document a justified shared token in DESIGN.md.")
        return 1
    print("Design token diff guard: pass (CSS only; rendered review still required).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
