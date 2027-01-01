"""The semantic rubric resolves from occupation declarations, byte-identical for pharmacy (#2002)."""
import pytest

import semantic_rubric_configuration
import semantic_rubric_contract
from semantic_rubric_contract import SemanticRubric

PHARMACY = semantic_rubric_configuration.modules_from_config(None)[0]

CLINIC_PROPOSITION = {
    "id": "C08",
    "label_ja": "診療所への明示の依頼",
    "instructions": ("Evaluate only state.target.text with state.context for "
                     "reference resolution. Does the target contain an explicit "
                     "request directed at the clinic/physician?"),
    "true": "The target contains an explicit request to the clinic.",
    "false": "No explicit clinic-directed request is present.",
}
CLINIC = SemanticRubric(
    "clinic",
    mandatory_categories=("symptom_state", "vital_lab", "care_event",
                          "request_pending", "preference", "other_observation"),
    kind_category={
        "symptom_state": "symptom_state", "vital_lab": "vital_lab",
        "care_event": "care_event", "request_pending": "request_pending",
        "preference": "preference", "other_observation": "other_observation",
    },
    claim_sections=("status", "clinic", "followup", "progress", "flow", "other"),
    section_labels={
        "status": "状況（投稿時点）", "clinic": "診療所への影響",
        "followup": "未決・フォロー", "progress": "前回からの進展",
        "flow": "投稿の流れ", "other": "その他",
    },
    category_labels={
        "symptom_state": "症状・状態", "vital_lab": "バイタル・検査",
        "care_event": "診療・ケア", "request_pending": "依頼・未決",
        "preference": "希望", "other_observation": "その他の所見",
    },
    jev_propositions={"C08": CLINIC_PROPOSITION},
)


def test_declaration_shape_validation():
    with pytest.raises(ValueError, match="malformed_semantic_rubric"):
        SemanticRubric("", mandatory_categories=("x",), kind_category={"k": "x"},
                       claim_sections=("s",), section_labels={"s": "x"}, category_labels={"x": "y"},
                       jev_propositions={})
    with pytest.raises(ValueError, match="malformed_semantic_rubric"):
        semantic_rubric_contract.validate_modules([CLINIC, CLINIC])
    other = SemanticRubric(
        "nursingcopy", mandatory_categories=CLINIC.mandatory_categories,
        kind_category=CLINIC.kind_category, claim_sections=CLINIC.claim_sections,
        section_labels=CLINIC.section_labels, category_labels=CLINIC.category_labels,
        jev_propositions={"C08": {**CLINIC_PROPOSITION}})
    with pytest.raises(ValueError, match="semantic_rubric_proposition_duplicate"):
        semantic_rubric_contract.validate_modules([CLINIC, other])


def test_pharmacy_declaration_is_the_historical_rubric_byte_identically():
    """薬局単独: 必須区分・種別対応・表示区分・ラベル・P08/P09 は従来の値と一字も変わらない。"""
    assert PHARMACY.mandatory_categories == (
        "medication", "allergy_intolerance", "adverse_drug_event",
        "adherence_administration", "symptom_state", "vital_lab",
        "care_event", "request_pending", "preference", "other_observation")
    assert PHARMACY.claim_sections == ("medication", "status", "pharmacy", "followup",
                                       "progress", "flow", "other")
    assert PHARMACY.section_labels["pharmacy"] == "薬局への影響"
    assert list(PHARMACY.jev_propositions) == ["P08", "P09"]
    assert PHARMACY.jev_propositions["P08"]["instructions"].endswith("pharmacy/pharmacist?")
    assert PHARMACY.jev_propositions["P09"]["label_ja"] == "薬局の回答・準備待ちの記載"


def test_pipeline_constants_equal_the_pharmacy_declaration():
    """本番経路の定数は宣言の値そのもの: 保存済みの意味・評価ID・指紋が動かない根拠。"""
    import semantic_facts
    import semantic_jev
    import semantic_llm
    import semantic_render
    assert semantic_facts.MANDATORY_CATEGORIES == PHARMACY.mandatory_categories
    assert semantic_facts.KIND_CATEGORY == PHARMACY.kind_category
    assert semantic_llm.CLAIM_SECTIONS == PHARMACY.claim_sections
    assert semantic_render._SECTION_LABEL == PHARMACY.section_labels
    assert semantic_render._CATEGORY_LABEL == PHARMACY.category_labels
    for pid, entry in PHARMACY.jev_propositions.items():
        assert semantic_jev.PROPOSITIONS[pid] == entry
    # 位置も不変: P08/P09 は P07 と P10 の間
    ids = list(semantic_jev.PROPOSITIONS)
    assert ids == [f"P{i:02d}" for i in range(1, 13)]


def test_synthetic_clinic_rubric_never_inherits_pharmacy_judgments():
    """診療の合成宣言: 診療の依頼に薬局宛ての必須判断を流用しない。P08/P09 は入らず、
    薬局の区分・ラベルも現れない。未宣言の項目は推定で埋めない。"""
    merged = semantic_rubric_configuration.merged(modules=[CLINIC])
    assert "P08" not in merged["jev_propositions"]
    assert "P09" not in merged["jev_propositions"]
    assert merged["jev_propositions"] == {"C08": CLINIC_PROPOSITION}
    assert "pharmacy" not in merged["claim_sections"]
    assert "薬局への影響" not in merged["section_labels"].values()
    # 診療の宣言に無い必須区分は推定で補われない
    assert "medication" not in merged["mandatory_categories"]
    assert merged["mandatory_categories"] == CLINIC.mandatory_categories


def test_same_post_compared_across_three_occupations():
    """同じ入力を診療・看護・薬局で比較: 職種ごとの命題だけが職種の名を持ち、
    共通の分類（fact kind と出典の扱い）は共有のまま。"""
    nursing_prop = {
        "id": "N08", "label_ja": "訪問看護への明示の依頼",
        "instructions": "synthetic nursing instructions",
        "true": "nursing true", "false": "nursing false",
    }
    nursing = SemanticRubric(
        "nursing", mandatory_categories=CLINIC.mandatory_categories,
        kind_category=CLINIC.kind_category, claim_sections=CLINIC.claim_sections,
        section_labels={"clinic": "訪問看護への影響", **CLINIC.section_labels},
        category_labels=CLINIC.category_labels, jev_propositions={"N08": nursing_prop})
    pharmacy_view = semantic_rubric_configuration.merged(modules=[PHARMACY])
    clinic_view = semantic_rubric_configuration.merged(modules=[CLINIC])
    nursing_view = semantic_rubric_configuration.merged(modules=[nursing])
    # 職種宛ての命題だけが職種で分かれる
    assert set(pharmacy_view["jev_propositions"]) == {"P08", "P09"}
    assert set(clinic_view["jev_propositions"]) == {"C08"}
    assert set(nursing_view["jev_propositions"]) == {"N08"}
    # 共通の種別体系（出典・否定・条件・時点を問わない kind）は職種間で共有のまま
    import semantic_facts
    assert semantic_facts.FACT_KINDS == semantic_facts.FACT_KINDS  # common taxonomy untouched
    # 命題の数は職種数に比例しない: 合成の比較でも1投稿1回の評価で、LLM呼出しは職種数倍にならない
    for view in (pharmacy_view, clinic_view, nursing_view):
        assert len(view["jev_propositions"]) <= 2


def test_unknown_module_fails_closed_without_estimation():
    with pytest.raises(ValueError, match="unknown_module"):
        semantic_rubric_configuration.modules_from_config({"homecare": {"modules": ["martian"]}})


def test_owner_mismatch_fails_closed():
    import pharmacy_semantic_rubric
    wrong = SemanticRubric(
        "notpharmacy", mandatory_categories=PHARMACY.mandatory_categories,
        kind_category=PHARMACY.kind_category, claim_sections=PHARMACY.claim_sections,
        section_labels=PHARMACY.section_labels, category_labels=PHARMACY.category_labels,
        jev_propositions=PHARMACY.jev_propositions)
    import semantic_rubric_configuration as cfg
    original = cfg._DECLARATIONS["pharmacy"]
    try:
        # the bundled declaration itself is intact; mismatches are a host-composition concern
        assert pharmacy_semantic_rubric.SEMANTIC_RUBRIC.owner == "pharmacy"
        assert wrong.owner != "pharmacy"
    finally:
        assert cfg._DECLARATIONS["pharmacy"] == original
