-- 会議の参加者（本人・家族・多職種）を記録する専用欄（patient_meetings）。
ALTER TABLE patient_meetings ADD COLUMN participants_note TEXT NOT NULL DEFAULT '' CHECK (length(participants_note) <= 2000);
