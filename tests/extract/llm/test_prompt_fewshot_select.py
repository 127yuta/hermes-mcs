"""Few-shot selection stays off by default and binds the exact examples it sends (fully synthetic)."""
import pytest

import extract_llm
import extract_llm_context
import extract_llm_engine
import extract_llm_prompts as prompts
import extraction_context
import inference_dependency_loss
import mcs_setup
import semantic_candidate
from extract_testkit import _message
from medications_testkit import store

__all__ = ["store"]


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


def _frame(store, **options):
    if store.db.execute("SELECT 1 FROM messages WHERE message_id=1").fetchone() is None:
        store.save_messages([_message(mid=1, project_id=1, body="完全合成。合成薬Aを中止。")])
    row = dict(store.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone())
    row.update(_source_binding=inference_dependency_loss.source_binding(store.db, 1, 1),
               _target=("", "合成モデル"))
    frame = extraction_context.prepare(store, row, model="合成モデル", contract=extract_llm._context_contract(),
        attempt={"auto_retry": 0}, enabled=False, base_context=None, version=extract_llm.EXTRACT_VERSION,
        **options)
    return row, frame


def test_default_frame_has_no_selection_field(store):
    row, frame = _frame(store)
    assert set(frame) == {"binding", "source", "text", "refs", "enabled", "digest", "artifact_id"}
    _, again = _frame(store, example_ids=None)
    assert again["artifact_id"] == frame["artifact_id"]
    assert extract_llm_context._example_kwargs({**row, "_frame": frame}) == {}


def test_selected_frame_is_frozen_reloaded_and_bound(store):
    row, plain = _frame(store)
    _, chosen = _frame(store, example_ids=(1, 3))
    assert chosen["artifact_id"] != plain["artifact_id"] and chosen["example_ids"] == [1, 3]
    assert chosen["binding"] != plain["binding"] and chosen["digest"] != plain["digest"]
    loaded = extraction_context.load(store.db, chosen["artifact_id"], row)
    assert loaded["example_ids"] == [1, 3]
    assert extraction_context.matches_attempt(loaded, row, model="合成モデル", contract=extract_llm._context_contract(),
                                              attempt={"auto_retry": 0}, enabled=False)
    _, reused = _frame(store, example_ids=[1, 3])
    assert reused["artifact_id"] == chosen["artifact_id"]
    bound = {**row, "_frame": loaded}
    assert extract_llm_context._chunk_context(bound, loaded["text"], checkpoint=True) != (
        extract_llm_context._chunk_context({**row, "_frame": plain}, plain["text"], checkpoint=True))
    assert extract_llm_context._example_kwargs(bound) == {"example_ids": [1, 3]}
    tampered = {**loaded, "example_ids": [1, 4]}
    assert not extraction_context.matches_attempt(tampered, row, model="合成モデル",
        contract=extract_llm._context_contract(), attempt={"auto_retry": 0}, enabled=False)


@pytest.mark.parametrize("ids", [[], [0], [3, 1], "1"])
def test_frame_refuses_an_invalid_selection(store, ids):
    with pytest.raises(ValueError, match="invalid_context_options"):
        _frame(store, example_ids=ids)


def test_first_request_prompts_use_the_selection_only_when_given():
    body = "完全合成。合成薬Aを中止。"
    common = {"context": None, "hints": None, "medication_hints": None, "references": None,
              "feedback": None, "posted_at": "2026-10-01 10:00"}
    plain = extract_llm_engine.first_request_prompts(body, **common)
    assert plain == extract_llm_engine.first_request_prompts(body, **common, example_ids=None)
    assert plain[0].startswith(prompts._PROMPT_HEAD)
    chosen = extract_llm_engine.first_request_prompts(body, **common, example_ids=[1])
    assert chosen[0].startswith(prompts._prompt_head([1])) and not chosen[0].startswith(prompts._PROMPT_HEAD)
    assert chosen[0].endswith(body + prompts._PROMPT_TAIL)


def test_setting_is_boolean_and_its_default_spelling_keeps_the_candidate():
    base = {"mcs_login_id": "synthetic", "mcs_account_user_id": 77, "notify_target": "slack:#synthetic"}
    for value in (True, False):
        assert mcs_setup.validate_config({**base, "extract": {"fewshot_select": value}}) == ([], [])
    errors, _ = mcs_setup.validate_config({**base, "extract": {"fewshot_select": "true"}})
    assert "extract.fewshot_select: true（有効）かfalse（無効）を指定してください" in errors
    default = semantic_candidate.candidate_fingerprint({})
    assert semantic_candidate.candidate_fingerprint({"extract": {"fewshot_select": False}}) == default
    assert semantic_candidate.candidate_fingerprint({"extract": {"fewshot_select": True}}) != default
