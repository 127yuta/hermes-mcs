-- 連絡が担う照会の複合参照（#1990）。番号は職種ごとの表で採番されるため、職種・対象種別・版と一緒に残す。
-- 連絡表だけができた頃の行は薬局の照会だけだったので、その所有元を移行する。種別と版が分からない古い行だけ空のまま残す。
ALTER TABLE contact_logs ADD COLUMN inquiry_module TEXT NOT NULL DEFAULT '' CHECK (length(inquiry_module) <= 32);
ALTER TABLE contact_logs ADD COLUMN inquiry_kind TEXT NOT NULL DEFAULT '' CHECK (length(inquiry_kind) <= 60);
ALTER TABLE contact_logs ADD COLUMN inquiry_version INTEGER CHECK (inquiry_version IS NULL OR inquiry_version > 0);
DROP TRIGGER contact_logs_append_only_update;
UPDATE contact_logs SET inquiry_module='pharmacy' WHERE inquiry_id IS NOT NULL;
CREATE TRIGGER contact_logs_append_only_update BEFORE UPDATE ON contact_logs
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE INDEX contact_logs_inquiry ON contact_logs(patient_id, inquiry_module, inquiry_id, thread_id);
