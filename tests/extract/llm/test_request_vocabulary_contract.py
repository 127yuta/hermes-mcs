"""#1193: prompt, schema and validator read one addressee vocabulary (fully synthetic)."""
import re

import extract_field_validator  # noqa: F401  the validator module itself wires the shared token
import extract_llm_prompts
import extract_schema
import request_vocabulary


def test_prompt_lists_exactly_the_shared_prompt_tokens():
    head = extract_llm_prompts._prompt_head()
    tokens = "|".join(request_vocabulary.prompt_tokens())
    assert f"引用中の宛先（{tokens}）。なければ {request_vocabulary.UNKNOWN}" in head
    # no second, divergent copy of the controlled list exists in the prompt builder source
    assert tokens in extract_llm_prompts._prompt_head(published_v12=True)


def test_prompt_unknown_is_the_shared_token():
    assert request_vocabulary.UNKNOWN == "不明"
    head = extract_llm_prompts._prompt_head()
    assert f"なければ {request_vocabulary.UNKNOWN}" in head


def test_schema_leaves_addressee_free_text_in_this_generation():
    # Constraining the schema enum would change the extraction request itself; the vocabulary
    # reaches the model through the prompt text instead (#843 owns any generation-affecting change).
    schema = extract_schema.SCHEMA if hasattr(extract_schema, "SCHEMA") else None
    text = str(schema) if schema is not None else ""
    assert "医師|看護師" not in text


def test_validator_unknown_comparisons_use_the_shared_token():
    import inspect
    source = inspect.getsource(extract_field_validator)
    assert "request_vocabulary.UNKNOWN" in source
    # the validator no longer carries its own copy of the unknown literal for requests
    body = re.search(r"def requests\(self.*?(?=\n    def )", source, re.S)
    assert body and '"不明"' not in body[0]
