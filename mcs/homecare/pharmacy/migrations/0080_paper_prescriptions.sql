-- 紙の院外処方箋（JAHIS11）の版付き構造化原指示（R06 #1626）。
-- 既存の処方行へ空列を広げず、紙由来の許可項目（52期限・62残薬・63分割・64リフィル・
-- 102総/今回・281変更制限/先発希望・原本由来）だけを処方版ごとに追記保持する。
-- 保険・公費・住所・電話・82番号・備考自由文は保存しない。
CREATE TABLE pharmacy_paper_prescriptions (
    prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
    version INTEGER NOT NULL CHECK (version > 0),
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    basis TEXT NOT NULL CHECK (basis IN ('rx_original', 'corrected')),
    source_version TEXT NOT NULL CHECK (source_version = '11'),
    expires_on TEXT CHECK (expires_on IS NULL OR (length(expires_on) = 10 AND date(expires_on, '+0 days') IS expires_on)),
    residual_instruction TEXT CHECK (residual_instruction IS NULL OR residual_instruction IN ('inquiry', 'reduce_inform')),
    split_total INTEGER CHECK (split_total IS NULL OR split_total BETWEEN 2 AND 99),
    split_current INTEGER CHECK (split_current IS NULL OR split_current BETWEEN 1 AND 99),
    refill_count INTEGER CHECK (refill_count IS NULL OR refill_count IN (2, 3)),
    work_digest TEXT NOT NULL CHECK (typeof(work_digest) = 'text' AND length(work_digest) = 64 AND work_digest NOT GLOB '*[^0-9a-f]*'),
    origin_json TEXT NOT NULL CHECK (json_valid(origin_json) AND json_type(origin_json) = 'object'),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    PRIMARY KEY (prescription_id, version),
    CHECK ((split_total IS NULL) = (split_current IS NULL) AND (split_total IS NULL OR split_current <= split_total))
);
CREATE INDEX pharmacy_paper_prescriptions_patient ON pharmacy_paper_prescriptions(patient_id, prescription_id, version);
CREATE TRIGGER pharmacy_paper_prescriptions_no_update BEFORE UPDATE ON pharmacy_paper_prescriptions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_paper_prescriptions_no_delete BEFORE DELETE ON pharmacy_paper_prescriptions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
