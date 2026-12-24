-- 訪問中に録った会話の音声（#1421）。音声の中身は台帳の隣の homecare_audio/ に、storage_key の名前で置く。
-- 1行は途切れずに届いた1区間。止めた（sealed）・途切れた（interrupted）区間は直さず、続きは新しい行で録る。
-- 消すときは行を残して state='deleted' と消した日時・理由の符号を持ち、ファイルを消せたら purged_at を入れる。
-- visit_date は開始したときの訪問の日付、session_tag はその端末のサインインから作った値で、片を受けるたびに照らす。
CREATE TABLE visit_audio (
  audio_id INTEGER PRIMARY KEY,
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  consent_id INTEGER NOT NULL REFERENCES audio_consents(consent_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  visit_date TEXT NOT NULL CHECK (date(visit_date) IS visit_date),
  session_tag TEXT NOT NULL CHECK (length(session_tag) = 32 AND session_tag NOT GLOB '*[^0-9a-f]*'),
  state TEXT NOT NULL CHECK (state IN ('recording', 'sealed', 'interrupted', 'deleted')),
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  next_seq INTEGER NOT NULL DEFAULT 0 CHECK (next_seq >= 0),
  samples INTEGER NOT NULL DEFAULT 0 CHECK (samples >= 0),
  has_gap INTEGER NOT NULL DEFAULT 0 CHECK (has_gap IN (0, 1)),
  last_digest TEXT NOT NULL DEFAULT '' CHECK (last_digest = '' OR length(last_digest) = 64),
  storage_key TEXT NOT NULL UNIQUE CHECK (length(storage_key) = 32 AND storage_key NOT GLOB '*[^0-9a-f]*'),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  delete_after REAL NOT NULL,
  record_confirmed_at REAL,
  deleted_at REAL,
  deleted_reason TEXT CHECK (deleted_reason IS NULL OR deleted_reason IN ('revoked', 'refused', 'expired')),
  purged_at REAL,
  CHECK ((state = 'deleted') = (deleted_at IS NOT NULL)),
  CHECK ((deleted_at IS NULL) = (deleted_reason IS NULL)),
  CHECK (purged_at IS NULL OR deleted_at IS NOT NULL)
);
CREATE UNIQUE INDEX visit_audio_recording ON visit_audio(visit_id) WHERE state = 'recording';
CREATE INDEX visit_audio_visit ON visit_audio(visit_id, audio_id);
CREATE INDEX visit_audio_patient ON visit_audio(patient_id) WHERE state <> 'deleted';
CREATE INDEX visit_audio_due ON visit_audio(delete_after) WHERE state <> 'deleted';
CREATE INDEX visit_audio_unpurged ON visit_audio(audio_id) WHERE deleted_at IS NOT NULL AND purged_at IS NULL;
-- その訪問では録音しないと決めた記録。録音が1つも無くても残し、その訪問では録音を始めさせない。
CREATE TABLE visit_audio_refusals (
  visit_id INTEGER PRIMARY KEY REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE TRIGGER visit_audio_refusals_append_only_update BEFORE UPDATE ON visit_audio_refusals
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_audio_refusals_append_only_delete BEFORE DELETE ON visit_audio_refusals
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
