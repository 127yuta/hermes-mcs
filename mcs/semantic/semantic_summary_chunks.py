"""意味解析の要約段の意味世代: 要約の依頼文・出力形式の世代番号と、旧世代の結果の見分け方。

The summary meaning generation is the one hand-raised number for what a
stored summary means (its prompt, output schema and request shape). It is
deliberately outside ``semantic_store.bundle_fingerprint``: the generation-1
prompt literals (``semantic_llm._SUMMARY_PROMPT`` and ``_REPAIR_SUFFIX``) stay
there byte for byte as compatibility tokens, so raising the generation never
invalidates the facts, assessments or the summaries readers show today. A
summary of an older generation stays current until its replacement is written;
``semantic_runtime.execution_generation`` names generations from 2 on so the
existing bounded reprocess queue re-runs the completed jobs.
"""
from __future__ import annotations

SUMMARY_MEANING_GENERATION = 1

# Stored meta key of a summary-stage row written under generation 2 or later.
# Absent means generation 1, so generation-1 receipts keep their exact meta.
META_KEY = "summary_meaning_generation"


def summary_meaning_generation() -> int:
    """The summary meaning generation this code writes."""
    return SUMMARY_MEANING_GENERATION


def row_generation(meta) -> int:
    """Summary meaning generation one stored summary-stage row was written under."""
    value = meta.get(META_KEY) if isinstance(meta, dict) else None
    return value if type(value) is int and value >= 1 else 1


def row_current(meta) -> bool:
    """Whether a stored summary-stage row belongs to the generation this code writes."""
    return row_generation(meta) == summary_meaning_generation()


def generation_meta() -> dict:
    """Meta to add to a summary-stage row written now (empty for generation 1)."""
    generation = summary_meaning_generation()
    return {} if generation == 1 else {META_KEY: generation}
