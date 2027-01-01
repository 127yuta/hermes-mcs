-- 災害のときに確かめる患者の一覧（#666）。災害ごとの確認と、その経過の監査。
-- 確認の記録は追記だけ。今の状態は患者ごとの最新の記録で、消したり直したりしない。
CREATE TABLE disasters (
  disaster_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 60),
  kind TEXT NOT NULL CHECK (kind IN ('drill', 'actual')),
  started_on TEXT NOT NULL CHECK (date(started_on) IS started_on),
  ended_on TEXT CHECK (ended_on IS NULL OR date(ended_on) IS ended_on),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE disaster_check_events (
  event_id INTEGER PRIMARY KEY,
  disaster_id INTEGER NOT NULL REFERENCES disasters(disaster_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  status TEXT NOT NULL CHECK (status IN ('reached', 'unreachable', 'visited')),
  reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 200),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL
);
CREATE INDEX disaster_check_events_pair ON disaster_check_events(disaster_id, patient_id, at);
CREATE TRIGGER disaster_check_events_no_update BEFORE UPDATE ON disaster_check_events
BEGIN SELECT RAISE(ABORT, 'disaster_check_events is append-only'); END;
CREATE TRIGGER disaster_check_events_no_delete BEFORE DELETE ON disaster_check_events
BEGIN SELECT RAISE(ABORT, 'disaster_check_events is append-only'); END;
