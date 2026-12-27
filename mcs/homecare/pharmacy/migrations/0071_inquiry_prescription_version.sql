-- 送付時点の処方版だけを保存する。既存の照会では当時の版を推定しない。
ALTER TABLE pharmacy_inquiries ADD COLUMN sent_prescription_version INTEGER
    CHECK(sent_prescription_version > 0);

-- 同じ患者の別の退院回に回答を転用しないよう、過去の紐付けも照合する。
CREATE INDEX pharmacy_discharge_entries_inquiry ON pharmacy_discharge_entries(patient_id, inquiry_id)
    WHERE inquiry_id IS NOT NULL;
