"""同じ患者・同日・同じ処方元で、別の受付を明示した合成履歴を作る。"""

import pharmacy_prescriptions as prescriptions


def separate_decision(preview):
    """先行処方を作った試験だけが呼ぶ。対象が消えたときは通常の登録に切り替えない。"""
    registration = preview["registration"]
    assert registration["count"] > 0
    choice = {"action": "separate", "reason": "distinct", "review": registration["review"]}
    return {"registration_choice": choice, "expected_digest": registration["digests"]["distinct"]}


def create_separate(db, values, *, actor):
    return prescriptions.create(db, values, actor=actor, **separate_decision(prescriptions.draft(db, values)))
