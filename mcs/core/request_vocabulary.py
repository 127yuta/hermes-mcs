"""Canonical request-addressee vocabulary shared by the extraction prompt, validation and matching.

One table fixes three different things that must not drift apart:

- ``prompt``: the controlled token the extraction prompt asks the model to emit. These tokens are
  the stored extraction contract and never change outside a generation switch (#843).
- ``variants``: unambiguous spellings of the same profession. Normalization compares addressees by
  canonical profession so a spelling variant (ケアマネジャー/ケアマネ) is the same addressee. Words
  that can mean more than one thing (先生, クリニック) are never variants: an ambiguous word must not
  decide a profession or a sender.
- ``target_words``: the legacy own-office target words of ``addressee.PROFESSION_TARGET_WORDS``.
  They keep their exact historical meaning, including facility words, because changing them would
  change the existing pharmacy signals. They are not normalization variants.

本人・その他 are canonical categories without a prompt token: the extraction contract predates them,
so the model is not asked to emit them in this generation. 不明 stays the explicit unknown — a
request without a word for its addressee keeps it instead of being guessed from its content.
"""
from __future__ import annotations

from dataclasses import dataclass

UNKNOWN = "不明"


@dataclass(frozen=True)
class Profession:
    canonical: str
    prompt: str | None
    variants: tuple[str, ...]
    target_words: tuple[str, ...]


PROFESSIONS = (
    Profession("医師", "医師", ("医師",), ("医師", "先生", "クリニック")),
    Profession("看護師", "看護師", ("看護師", "訪問看護師", "訪問看護", "ステーション"),
               ("看護師", "訪問看護", "ステーション")),
    Profession("薬剤師", "薬剤師", ("薬剤師", "薬局", "調剤薬局", "調剤"),
               ("薬剤師", "薬局", "調剤")),
    Profession("ケアマネジャー", "ケアマネ", ("ケアマネ", "ケアマネジャー", "ケアマネージャー"), ()),
    Profession("介護士", "介護士", ("介護士",), ()),
    Profession("家族", "家族", ("家族",), ()),
    Profession("本人", None, ("本人",), ()),
    Profession("その他", None, ("その他",), ()),
)

_VARIANT_TO_CANONICAL = {}
for _profession in PROFESSIONS:
    for _variant in _profession.variants:
        if _variant in _VARIANT_TO_CANONICAL:
            raise ValueError(f"addressee variant shared by two professions: {_variant}")
        _VARIANT_TO_CANONICAL[_variant] = _profession.canonical


def normalize(word):
    """Canonical profession for an unambiguous spelling, else None (unknown or ambiguous)."""
    if not isinstance(word, str):
        return None
    return _VARIANT_TO_CANONICAL.get(word.strip())


def same_profession(first, second) -> bool:
    """Whether two addressee spellings mean the same canonical profession."""
    first, second = normalize(first), normalize(second)
    return first is not None and first == second


def prompt_tokens() -> tuple[str, ...]:
    """Controlled tokens the extraction prompt lists, in their contract order."""
    return tuple(profession.prompt for profession in PROFESSIONS if profession.prompt is not None)


# Historical key order of addressee.PROFESSION_TARGET_WORDS — word order reaches SQL parameters
# and note text in multi-profession compositions, so the table reproduces it exactly.
_TARGET_WORD_ORDER = ("薬剤師", "看護師", "医師")


def target_word_table() -> dict[str, tuple[str, ...]]:
    """The legacy own-office target words keyed by the canonical short profession key."""
    table = {profession.canonical: profession.target_words
             for profession in PROFESSIONS if profession.target_words}
    return {key: table[key] for key in _TARGET_WORD_ORDER if key in table}
