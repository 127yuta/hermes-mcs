"""電話前に、患者の照会を台帳IDで一括照合する。宛先の自由記載から相手を推測しない。"""
import json


def inquiries_for_contacts(db, patient_id, ids):
    """Only unanswered, submitted inquiries bound to the patient's active records."""
    return {row["inquiry_id"]: dict(row) for row in db.execute(
        "SELECT i.inquiry_id,i.kind,i.version,i.sent_at,i.target_drug,i.content,i.rationale,i.to_whom,"
        "i.prescription_id,p.version AS prescription_version FROM pharmacy_inquiries i "
        "LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=i.prescription_id AND p.patient_id=i.patient_id "
        "WHERE i.patient_id=? AND i.status='sent' AND i.answered_at IS NULL AND i.sent_at IS NOT NULL "
        "AND (i.prescription_id IS NULL OR (p.prescription_id IS NOT NULL AND p.voided_at IS NULL)) "
        "AND i.inquiry_id IN (SELECT value FROM json_each(?))", (patient_id, json.dumps(sorted(ids))))}
