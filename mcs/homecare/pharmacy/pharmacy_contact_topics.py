"""電話前に、患者の照会を台帳IDで一括照合する。宛先の自由記載から相手を推測しない。"""
import json


def inquiries_for_contacts(db, patient_id, refs):
    """Only unanswered, submitted inquiries bound to the patient's active records, keyed by target kind and ID."""
    ids = {ref["id"] for ref in refs}
    found = {}
    for row in db.execute(
            "SELECT i.inquiry_id,i.kind,i.version,i.sent_at,i.target_drug,i.content,i.rationale,i.to_whom,"
            "i.prescription_id,p.version AS prescription_version FROM pharmacy_inquiries i "
            "LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=i.prescription_id AND p.patient_id=i.patient_id "
            "WHERE i.patient_id=? AND i.status='sent' AND i.answered_at IS NULL AND i.sent_at IS NOT NULL "
            "AND (i.prescription_id IS NULL OR (p.prescription_id IS NOT NULL AND p.voided_at IS NULL)) "
            "AND i.inquiry_id IN (SELECT value FROM json_each(?))", (patient_id, json.dumps(sorted(ids)))):
        item = dict(row)
        item["subject"] = item["target_drug"] or item["content"][:60]
        item["fields"] = [["照会先", item["to_whom"]], ["対象薬", item["target_drug"]],
                          ["照会内容", item["content"]], ["根拠", item["rationale"]]]
        found[(item["kind"], item["inquiry_id"])] = item
    return found
