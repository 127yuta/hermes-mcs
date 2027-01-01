"""The pharmacy module's lightweight declaration of its semantic rubric (#2002).

Every value reproduces the historical pharmacy rubric exactly: the ten mandatory
categories, the fact-kind map, the claim sections (with the ``pharmacy`` section),
their display labels, and the P08/P09 propositions that ask about pharmacy-directed
requests and pending pharmacy answers. Pure data: importing this module never imports
the occupation's API, routes, screens or ledger code. The proposition strings are the
exact evaluation text of the stored semantic pipeline; changing them would invalidate
stored analyses, so they never diverge from the canonical values they declare.
"""
from semantic_rubric_contract import SemanticRubric

_P08 = {
    "id": "P08",
    "label_ja": "薬局への明示の依頼",
    "instructions": ("Evaluate only state.target.text with state.context for "
                     "reference resolution. Does the target contain an explicit "
                     "request directed at the pharmacy/pharmacist?"),
    "true": "The target contains an explicit request to pharmacy.",
    "false": "No explicit pharmacy-directed request is present.",
}
_P09 = {
    "id": "P09",
    "label_ja": "薬局の回答・準備待ちの記載",
    "instructions": ("Evaluate only state.target.text with state.context for "
                     "reference resolution. Does the target state that a "
                     "pharmacy-related answer, confirmation, or preparation is "
                     "being awaited?"),
    "true": ("The target says a pharmacy response/confirmation/"
             "preparation is pending."),
    "false": "No pharmacy-pending state is described.",
}

SEMANTIC_RUBRIC = SemanticRubric(
    "pharmacy",
    mandatory_categories=(
        "medication", "allergy_intolerance", "adverse_drug_event",
        "adherence_administration", "symptom_state", "vital_lab",
        "care_event", "request_pending", "preference", "other_observation",
    ),
    kind_category={
        "medication_event": "medication",
        "medication_exposure": "medication",
        "allergy_intolerance": "allergy_intolerance",
        "adverse_drug_event": "adverse_drug_event",
        "adherence_administration": "adherence_administration",
        "symptom_state": "symptom_state",
        "vital_lab": "vital_lab",
        "care_event": "care_event",
        "request_pending": "request_pending",
        "preference": "preference",
        "other_observation": "other_observation",
    },
    claim_sections=("medication", "status", "pharmacy", "followup",
                    "progress", "flow", "other"),
    section_labels={
        "medication": "薬剤・処方",
        "status": "状況（投稿時点）",
        "pharmacy": "薬局への影響", "followup": "未決・フォロー",
        "progress": "前回からの進展", "flow": "投稿の流れ",
        "other": "その他",
    },
    category_labels={
        "medication": "薬剤", "allergy_intolerance": "アレルギー・不耐",
        "adverse_drug_event": "有害事象", "adherence_administration": "服薬・投与",
        "symptom_state": "症状・状態", "vital_lab": "バイタル・検査",
        "care_event": "診療・ケア", "request_pending": "依頼・未決",
        "preference": "希望", "other_observation": "その他の所見",
    },
    jev_propositions={"P08": _P08, "P09": _P09},
)
