"""Delivery limits and text accounting shared by the planner and the card validator."""
from __future__ import annotations

MAX_TOTAL_TEXT = 4000
MAX_PARTS = 256  # A render over this bound must be held before publication.
SECTION_RULE = "─" * 12


def block_cost(item) -> int:
    """Count the rendered wrapper as well as the text, including every quote prefix."""
    kind = item["type"]
    if kind in ("heading", "text"):
        return len(item.get("text") or "") + 4
    if kind == "quote":
        return sum(len(line) + 3 for line in (item.get("text") or "").splitlines())
    if kind == "field":
        return len(item.get("name") or "") + len(item.get("value") or "") + 6
    return 0


def blocks_cost(containers) -> int:
    return sum(block_cost(item) for item in containers)


def subtext_cost(line: str) -> int:
    """Discord subtext includes the '-# ' prefix and a joining newline."""
    return len(line) + 4


def footer_item_cost(item) -> int:
    if item["type"] != "text":
        return 0
    return sum(subtext_cost(line) for line in item["text"].splitlines())


def footer_cost(footer) -> int:
    return sum(footer_item_cost(item) for item in footer)


def divider_cost(containers) -> int:
    """Compact Discord cards retain each divider and both surrounding newlines."""
    return (len(SECTION_RULE) + 2) * sum(
        bool(item.get("rule")) and item.get("type") != "meta" for item in containers)


def original_cost(original: str) -> int:
    """Count the original-text marker and each additional quoted line."""
    return 9 + len(original) + 3 * original.count("\n")
