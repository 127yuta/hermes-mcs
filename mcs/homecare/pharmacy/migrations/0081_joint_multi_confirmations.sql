-- 医師との同時訪問・複数名での訪問に関する人確認の記録（#1345）。
-- 算定の可否は断定せず、患者・家族の同意日、主治医の在宅時医学総合管理料の算定確認日、
-- 処方医の複数名訪問の必要性確認と理由、医師訪問日の出所（external_visit / mcs_post / manual）だけを事実として記録する。
CREATE TABLE pharmacy_joint_multi_confirmations (
  confirmation_id INTEGER PRIMARY KEY,
  visit_id INTEGER NOT NULL UNIQUE REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  confirmation_kind TEXT NOT NULL CHECK (confirmation_kind IN ('physician_joint', 'multi_staff')),
  consent_on TEXT CHECK (consent_on IS NULL OR date(consent_on) IS consent_on),
  consent_recipient TEXT NOT NULL DEFAULT '' CHECK (length(consent_recipient) <= 100),
  zaisokan_confirmed_on TEXT CHECK (zaisokan_confirmed_on IS NULL OR date(zaisokan_confirmed_on) IS zaisokan_confirmed_on),
  physician_name TEXT NOT NULL DEFAULT '' CHECK (length(physician_name) <= 100),
  physician_visit_source TEXT NOT NULL DEFAULT '' CHECK (physician_visit_source IN ('', 'external_visit', 'mcs_post', 'manual')),
  physician_visit_ref TEXT NOT NULL DEFAULT '' CHECK (length(physician_visit_ref) <= 120),
  necessity_confirmed_on TEXT CHECK (necessity_confirmed_on IS NULL OR date(necessity_confirmed_on) IS necessity_confirmed_on),
  necessity_source TEXT NOT NULL DEFAULT '' CHECK (length(necessity_source) <= 120),
  necessity_reason TEXT NOT NULL DEFAULT '' CHECK (length(necessity_reason) <= 500),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 300),
  confirmed_by INTEGER NOT NULL REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX pharmacy_joint_multi_confirmations_patient ON pharmacy_joint_multi_confirmations(patient_id, confirmation_kind);
