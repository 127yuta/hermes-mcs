-- Referral intake ledger (#669): inquiries stay out of the patient table until they start.
-- A declined inquiry keeps its name indefinitely for matching a later re-referral, which is a new row.
CREATE TABLE referrals (
  referral_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 60),
  kana TEXT NOT NULL DEFAULT '' CHECK (length(kana) <= 60),
  birth_date TEXT CHECK (birth_date IS NULL OR birth_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  source_org TEXT NOT NULL DEFAULT '' CHECK (length(source_org) <= 100),
  source_contact TEXT NOT NULL DEFAULT '' CHECK (length(source_contact) <= 60),
  referral_date TEXT NOT NULL CHECK (referral_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  stage TEXT NOT NULL DEFAULT 'consultation' CHECK (stage IN ('consultation', 'preparation', 'started', 'declined')),
  patient_id INTEGER REFERENCES patients(patient_id),
  decline_reason TEXT CHECK (decline_reason IS NULL OR decline_reason IN
    ('out_of_scope', 'other_office', 'capacity', 'withdrawn', 'other')),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX referrals_stage ON referrals(stage, referral_date);
CREATE INDEX referrals_source ON referrals(source_org, referral_date);
CREATE INDEX referrals_patient ON referrals(patient_id) WHERE patient_id IS NOT NULL;

-- Append-only stage history: 受け入れの経過と日付. The current stage on the referral row is a fold of this.
CREATE TABLE referral_stages (
  row_id INTEGER PRIMARY KEY,
  referral_id INTEGER NOT NULL REFERENCES referrals(referral_id),
  stage TEXT NOT NULL CHECK (stage IN ('consultation', 'preparation', 'started', 'declined')),
  on_date TEXT NOT NULL CHECK (on_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL
);
CREATE INDEX referral_stages_referral ON referral_stages(referral_id, row_id);
CREATE TRIGGER referral_stages_append_only_update BEFORE UPDATE ON referral_stages
BEGIN SELECT RAISE(ABORT, 'referral_stages is append-only'); END;
CREATE TRIGGER referral_stages_append_only_delete BEFORE DELETE ON referral_stages
BEGIN SELECT RAISE(ABORT, 'referral_stages is append-only'); END;
