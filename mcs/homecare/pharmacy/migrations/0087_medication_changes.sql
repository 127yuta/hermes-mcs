-- #1760 変更の対象はこの処方版の表示順。以前の版と明示撤回は処方の監査記録に残す。
-- 旧形式の NULL から定期、臨時、継続のいずれも推定しない。
ALTER TABLE pharmacy_prescriptions ADD COLUMN medication_changes TEXT
    CHECK (medication_changes IS NULL OR
           (json_valid(medication_changes) AND json_type(medication_changes)='array'
            AND json_array_length(medication_changes) BETWEEN 1 AND 240));
