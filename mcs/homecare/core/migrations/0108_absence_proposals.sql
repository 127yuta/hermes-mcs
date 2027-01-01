-- 入院の予告（候補）の生履（#568）。確定前の予定は配達停止・訪問取消・退去に反映しない。
-- 状態の変化は追記だけ。採用したときだけ確定の不在期間（patient_absences）ができる。
CREATE TABLE absence_proposals (
  proposal_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK (kind IN ('hospital', 'overnight', 'short_stay', 'pause')),
  planned_start TEXT NOT NULL CHECK (date(planned_start) IS planned_start),
  planned_end TEXT CHECK (planned_end IS NULL OR date(planned_end) IS planned_end),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  status TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'postponed', 'adopted', 'withdrawn')),
  absence_id INTEGER REFERENCES patient_absences(absence_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX absence_proposals_patient ON absence_proposals(patient_id, status);
