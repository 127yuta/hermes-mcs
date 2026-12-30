-- #1867 「今回だけ」の包装の印はこの処方版の群と時点に結び付ける。以前の版の印は処方の監査記録に残す。
-- NULL は印なし。既存の行は書き換えない。
ALTER TABLE pharmacy_prescriptions ADD COLUMN onetime TEXT
    CHECK (onetime IS NULL OR (json_valid(onetime) AND json_type(onetime)='object'));
