-- 保険の別を core の patient_coverages へ写す（#1186）。確認記録と文書の根拠が指すので、番号と版は変えない。
-- 番号や期間が衝突したら上書きせず、更新の全体を元に戻す。
-- 一方通行: この移行を当てた台帳は前の版では開けない。戻すときはバックアップから復元する。
INSERT INTO patient_coverages(coverage_id,patient_id,kind,care_level,started_on,ended_on,cert_valid_until,
  confirmed_on,confirmed_method,note,version)
SELECT coverage_id,patient_id,kind,care_level,started_on,ended_on,cert_valid_until,
  confirmed_on,confirmed_method,note,version FROM pharmacy_patient_coverages;

-- 確認記録の参照先を core の表へ張り直す。列と検査は 0028 と同じ。
CREATE TABLE pharmacy_care_reviews_new (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    state TEXT NOT NULL CHECK (state IN ('applying','changing','verified','archive')),
    reviewed_on TEXT NOT NULL,
    coverage_id INTEGER REFERENCES patient_coverages(coverage_id),
    care_level TEXT NOT NULL DEFAULT '',
    started_on TEXT NOT NULL DEFAULT '',
    ended_on TEXT NOT NULL DEFAULT '',
    cert_valid_until TEXT NOT NULL DEFAULT '',
    certificate_id INTEGER REFERENCES patient_files(file_id),
    share_card_id INTEGER REFERENCES patient_files(file_id),
    share_percent INTEGER CHECK (share_percent BETWEEN 1 AND 100),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    at REAL NOT NULL,
    CHECK ((state IN ('verified','archive')) = (coverage_id IS NOT NULL)),
    CHECK (certificate_id IS NULL OR certificate_id IS NOT share_card_id)
);
INSERT INTO pharmacy_care_reviews_new(review_id,patient_id,state,reviewed_on,coverage_id,care_level,started_on,ended_on,
  cert_valid_until,certificate_id,share_card_id,share_percent,actor_staff_id,at)
SELECT review_id,patient_id,state,reviewed_on,coverage_id,care_level,started_on,ended_on,
  cert_valid_until,certificate_id,share_card_id,share_percent,actor_staff_id,at FROM pharmacy_care_reviews;
DROP TABLE pharmacy_care_reviews;
ALTER TABLE pharmacy_care_reviews_new RENAME TO pharmacy_care_reviews;
CREATE INDEX pharmacy_care_reviews_patient ON pharmacy_care_reviews(patient_id,review_id);
-- 登録のときの検査。後で医療保険に直した期間や取り下げた証の記録も残っているので、行を写した後に付ける。
CREATE TRIGGER pharmacy_care_reviews_patient BEFORE INSERT ON pharmacy_care_reviews
WHEN (NEW.coverage_id IS NOT NULL AND (SELECT patient_id FROM patient_coverages WHERE coverage_id=NEW.coverage_id AND kind='care') IS NOT NEW.patient_id)
  OR (NEW.certificate_id IS NOT NULL AND (SELECT patient_id FROM patient_files WHERE file_id=NEW.certificate_id AND kind='document' AND withdrawn_at IS NULL) IS NOT NEW.patient_id)
  OR (NEW.share_card_id IS NOT NULL AND (SELECT patient_id FROM patient_files WHERE file_id=NEW.share_card_id AND kind='document' AND withdrawn_at IS NULL) IS NOT NEW.patient_id)
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_care_reviews_append_only_update BEFORE UPDATE ON pharmacy_care_reviews
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_care_reviews_append_only_delete BEFORE DELETE ON pharmacy_care_reviews
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

-- 元の表は写しの控えとして残し、以後は書き込まない。
CREATE TRIGGER pharmacy_patient_coverages_moved_insert BEFORE INSERT ON pharmacy_patient_coverages
BEGIN SELECT RAISE(ABORT, 'moved_to_core'); END;
CREATE TRIGGER pharmacy_patient_coverages_moved_update BEFORE UPDATE ON pharmacy_patient_coverages
BEGIN SELECT RAISE(ABORT, 'moved_to_core'); END;
CREATE TRIGGER pharmacy_patient_coverages_moved_delete BEFORE DELETE ON pharmacy_patient_coverages
BEGIN SELECT RAISE(ABORT, 'moved_to_core'); END;
