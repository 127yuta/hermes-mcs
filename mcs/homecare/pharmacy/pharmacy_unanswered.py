"""The pharmacy module's lightweight declaration of unanswered detection (#1974).

Every value reproduces the historical pharmacist_request_unanswered /
pharmacist_inquiry_unanswered behavior exactly: the same stored type keys, the same
displays, the same physician whole-target set and the same medication-inquiry kind.
The office's own target words are not part of this declaration — they follow the
resolved self professions at detection time.  The module is pure data: importing it
never imports the detectors, the occupation's API, routes, screens or ledger code.
"""
from unanswered_contract import UnansweredInquirySpec, UnansweredModule, UnansweredRequestSpec

# requests.to values meaning 'addressed to a physician' (the extractor's enum is 医師;
# free spellings like 主治医・往診医師 also occur). Whole values, not substrings:
# 医療事務 or a therapist called 先生 is not a physician.  This set is the pharmacy's
# declaration of which target spellings its inquiries address; it moved here from the
# detector module unchanged so detection, re-evaluation and display read one owner.
PHYSICIAN_TARGETS = frozenset(("医師", "ドクター", "Dr", "Dr.",
                               *(f"{role}医{tail}" for role in ("主治", "担当", "往診", "訪問", "在宅")
                                 for tail in ("", "師"))))

UNANSWERED = UnansweredModule(
    "pharmacy",
    request=UnansweredRequestSpec(
        signal_type="pharmacist_request_unanswered",
        occupation="薬剤師",
        label="依頼への返信未記録"),
    inquiry=UnansweredInquirySpec(
        signal_type="pharmacist_inquiry_unanswered",
        sender="薬局",
        addressee="医師",
        targets=PHYSICIAN_TARGETS,
        label="照会の返答未記録",
        inquiry="medication"),
)
