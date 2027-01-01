"""Tests for the additive CSS dimension guard."""
from pathlib import Path
from runpy import run_path

guard = run_path(str(Path(__file__).resolve().parents[2] / "scripts/development/check_design_tokens.py"))
introduced = guard["introduced"]
net_introduced = guard["net_introduced"]


def test_existing_literal_and_documented_token_usage():
    assert not introduced(".x { padding: 13px; }", ".x { padding: 13px; gap: var(--space-8); }")


def test_multiple_new_literals_in_one_rule():
    found = introduced("", ".x { padding: 7px; font-size: 0.9rem; border-radius: 17px; }")
    assert len(found) == 3


def test_repeated_literal_and_comment():
    found = introduced(".x { gap: 5px; }", ".x { gap: 5px; } /* margin: 15px */ .y { gap: 5px; }")
    assert found == {("gap", "5px"): 1}


def test_responsive_and_dimension_values():
    found = introduced("", "@media (max-width: 900px) { .x { min-height: 37px; width: 100%; } }")
    assert found == {("min-height", "37px"): 1}


def test_moved_literals_have_no_net_increase():
    before = ".x { padding: 13px; width: 24px; }"
    assert not net_introduced([before, ""], ["", ".x { padding: 13px; width: 24px; }"])


def test_repeated_literal_still_counts_after_a_move():
    before = ".x { padding: 13px; }"
    after = ".x { padding: 13px; } .y { padding: 13px; }"
    assert net_introduced([before], [after]) == {("padding", "13px"): 1}
