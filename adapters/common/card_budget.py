"""Compatibility re-exports of the core notification card budget contract."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

try:
    import notify_card_budget as _budget
except ModuleNotFoundError as exc:
    if exc.name != "notify_card_budget":
        raise
    # Hermes can import a card worker with only the checkout root on sys.path.
    # Load the pure core contract file itself; do not initialize the flat MCS
    # namespace (_mcs_path) as an import side effect.
    path = Path(__file__).resolve().parents[2] / "mcs" / "notify" / "notify_card_budget.py"
    spec = importlib.util.spec_from_file_location("notify_card_budget", path)
    if spec is None or spec.loader is None:
        raise ImportError("notify_card_budget") from None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    _budget = module

MAX_PARTS = _budget.MAX_PARTS
MAX_TOTAL_TEXT = _budget.MAX_TOTAL_TEXT
SECTION_RULE = _budget.SECTION_RULE
block_cost = _budget.block_cost
blocks_cost = _budget.blocks_cost
divider_cost = _budget.divider_cost
footer_cost = _budget.footer_cost
footer_item_cost = _budget.footer_item_cost
original_cost = _budget.original_cost
subtext_cost = _budget.subtext_cost
