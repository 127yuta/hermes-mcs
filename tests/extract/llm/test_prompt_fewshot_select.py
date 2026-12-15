"""Few-shot selection stays off by default and binds the exact examples it sends (fully synthetic)."""
import pytest

import extract_llm_context
import extract_llm_prompts as prompts


def test_default_head_and_prompt_are_unchanged():
    assert prompts._prompt_head() is prompts._PROMPT_HEAD
    assert prompts._PROMPT_HEAD == prompts._PROMPT_SPEC + prompts._PROMPT_EXAMPLES
    assert (prompts._extract_prompt_context("合成文脈", None, ["合成指摘"])
            == prompts._extract_prompt_context("合成文脈", None, ["合成指摘"], example_ids=None))
    assert prompts._extract_prompt_context(None, None, None)[0] == prompts._PROMPT_HEAD


def test_examples_split_into_labelled_blocks_without_losing_bytes():
    blocks = prompts._EXAMPLE_BLOCKS
    assert "".join(blocks) == prompts._PROMPT_EXAMPLES
    assert [block.split(":", 1)[0] for block in blocks] == [f"例{i}" for i in range(1, len(blocks) + 1)]
    assert prompts._prompt_head(range(1, len(blocks) + 1)) == prompts._PROMPT_HEAD


def test_selection_follows_rule_candidates_in_stable_order():
    assert prompts.select_examples(None) is None
    anchor = prompts.select_examples({"v": 1})
    assert anchor == prompts._FEWSHOT_ANCHOR
    meds = prompts.select_examples({"v": 1, "medications": [{"name": "合成薬A"}]})
    assert meds == tuple(sorted(meds)) and set(anchor) <= set(meds)
    assert all("meds" in prompts._EXAMPLE_TOPICS[i - 1] for i in meds if i not in anchor)
    both = prompts.select_examples({"requests": [{"kind": "request"}], "medications": [{"name": "合成薬A"}]})
    assert set(meds) < set(both)
    assert prompts.select_examples({"medications": [], "requests": None}) == anchor


def test_selected_head_keeps_fixed_spec_first_and_only_the_chosen_blocks():
    ids = prompts.select_examples({"requests": [{"kind": "request"}]})
    head = prompts._prompt_head(ids)
    assert head.startswith(prompts._PROMPT_SPEC)
    assert head[len(prompts._PROMPT_SPEC):] == "".join(prompts._EXAMPLE_BLOCKS[i - 1] for i in ids)
    unchosen = set(range(1, len(prompts._EXAMPLE_BLOCKS) + 1)) - set(ids)
    assert unchosen and not any(f"\n例{i}:\n" in "\n" + head for i in unchosen)
    prompt, _ = prompts._extract_prompt_context("合成文脈", None, None, example_ids=ids)
    assert prompt.startswith(head) and prompt[len(head):].startswith(prompts._CTX_HEAD)
    assert prompts._prompt_head(ids) == head


@pytest.mark.parametrize("ids", [(), (0,), (2, 1), (1, 1), ("1",), (len(prompts._EXAMPLE_BLOCKS) + 1,)])
def test_invalid_selection_is_refused(ids):
    with pytest.raises(ValueError, match="prompt_example_ids"):
        prompts._prompt_head(ids)


def test_different_selections_bind_to_different_results():
    row = {"posted_at": "2026-10-01 10:00", "_target": ("local", "合成モデル"), "_source_binding": "合成"}
    default = extract_llm_context._chunk_context(row, None, checkpoint=True)
    one = extract_llm_context._chunk_context(row, None, checkpoint=True, prompt_head=prompts._prompt_head((1,)))
    two = extract_llm_context._chunk_context(row, None, checkpoint=True, prompt_head=prompts._prompt_head((1, 4)))
    assert len({default, one, two}) == 3
    assert extract_llm_context._chunk_context(
        row, None, checkpoint=True, prompt_head=prompts._prompt_head()) == default
