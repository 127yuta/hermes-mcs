"""#1193: one canonical request-addressee vocabulary, unambiguous normalization only (fully synthetic)."""
from request_vocabulary import PROFESSIONS, UNKNOWN, normalize, prompt_tokens, same_profession, target_word_table


def test_spelling_variants_normalize_to_the_same_profession():
    for group in (("ケアマネ", "ケアマネジャー", "ケアマネージャー"),
                  ("ステーション", "訪問看護", "訪問看護師", "看護師"),
                  ("薬局", "調剤薬局", "調剤", "薬剤師")):
        canon = normalize(group[0])
        assert canon is not None
        for spelling in group:
            assert normalize(spelling) == canon
            for other in group:
                assert same_profession(spelling, other)


def test_ambiguous_words_never_decide_a_profession():
    # 先生・クリニック・ドクター can name more than one kind of addressee; they stay
    # legacy target-match words and are never normalization evidence.
    for word in ("先生", "クリニック", "ドクター", "Dr", "Dr.", "院長", "部屋"):
        assert normalize(word) is None
    # Content words must not be guessed into an addressee either.
    for word in ("薬", "処方", "訪問", "残薬", "", "  ", "不明"):
        assert normalize(word) is None
    assert normalize(None) is None
    assert normalize(3) is None


def test_every_variant_is_unambiguous_across_professions():
    seen = {}
    for profession in PROFESSIONS:
        for variant in profession.variants:
            assert variant not in seen, f"{variant} shared by {seen.get(variant)} and {profession.canonical}"
            seen[variant] = profession.canonical
        assert profession.canonical in profession.variants


def test_prompt_tokens_keep_the_extraction_contract_order():
    assert prompt_tokens() == ("医師", "看護師", "薬剤師", "ケアマネ", "介護士", "家族")
    # 本人・その他 are canonical categories without a prompt token in this generation.
    assert normalize("本人") == "本人" and normalize("その他") == "その他"
    assert all(profession.prompt not in ("本人", "その他") for profession in PROFESSIONS)
    assert UNKNOWN == "不明"


def test_target_word_table_reproduces_the_legacy_matching():
    assert target_word_table() == {
        "薬剤師": ("薬剤師", "薬局", "調剤"),
        "看護師": ("看護師", "訪問看護", "ステーション"),
        "医師": ("医師", "先生", "クリニック"),
    }
    assert list(target_word_table()) == ["薬剤師", "看護師", "医師"]
    # Legacy target words are not normalization variants where they are ambiguous.
    assert normalize("先生") is None and normalize("クリニック") is None
    # but unambiguous target spellings normalize consistently with the matching table.
    assert normalize("薬局") == "薬剤師" and normalize("ステーション") == "看護師"


def test_professions_cover_the_issue_vocabulary():
    canonical = {profession.canonical for profession in PROFESSIONS}
    assert canonical == {"医師", "看護師", "薬剤師", "ケアマネジャー", "介護士", "家族", "本人", "その他"}
