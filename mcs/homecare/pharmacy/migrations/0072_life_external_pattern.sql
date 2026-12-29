-- 外部予定が改版されても、分担の登録時に参照した曜日・期間だけを展開する。
ALTER TABLE pharmacy_life_rules ADD COLUMN external_pattern TEXT
    CHECK(external_pattern IS NULL OR (external_id IS NOT NULL AND json_valid(external_pattern)
        AND json_type(external_pattern)='object'
        AND json_type(external_pattern,'$.rule') IS 'text'
        AND json_type(external_pattern,'$.start_date') IS 'text'
        AND json_type(external_pattern,'$.end_date') IS 'text'
        AND coalesce(json_type(external_pattern,'$.weekday') IN ('null','integer'),0)));
-- 既存の分担は同じ患者・予定・版のときだけ補う。履歴のない旧版は空欄を保つ。
DROP TRIGGER pharmacy_life_rules_no_update;
UPDATE pharmacy_life_rules AS r
SET external_pattern=json_object('rule',v.rule,'weekday',v.weekday,'start_date',v.start_date,'end_date',v.end_date)
FROM external_visits AS v
WHERE r.patient_id=v.patient_id AND r.external_id=v.external_id AND r.external_version=v.version AND v.active=1;
CREATE TRIGGER pharmacy_life_rules_no_update BEFORE UPDATE ON pharmacy_life_rules
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
