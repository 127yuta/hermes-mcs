-- 会議に欠席する人への照会と回答（#797）。問いは会議に結び、版を持つ。
-- 改訂は同じ問いの版を上げ、古い版への回答は歴史に残るが新しい版を閉じない。
CREATE TABLE meeting_inquiries (
  inquiry_id INTEGER PRIMARY KEY,
  meeting_id INTEGER NOT NULL REFERENCES patient_meetings(meeting_id),
  question TEXT NOT NULL CHECK (length(trim(question)) BETWEEN 1 AND 500),
  target TEXT NOT NULL DEFAULT '' CHECK (length(target) <= 100),
  due_on TEXT NOT NULL DEFAULT '' CHECK (due_on = '' OR date(due_on) IS due_on),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX meeting_inquiries_meeting ON meeting_inquiries(meeting_id);
CREATE TABLE meeting_inquiry_events (
  event_id INTEGER PRIMARY KEY,
  inquiry_id INTEGER NOT NULL REFERENCES meeting_inquiries(inquiry_id),
  kind TEXT NOT NULL CHECK (kind IN ('asked', 'revised', 'answered')),
  inquiry_version INTEGER NOT NULL,
  body TEXT NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 500),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL
);
CREATE INDEX meeting_inquiry_events_inquiry ON meeting_inquiry_events(inquiry_id, at);
CREATE TRIGGER meeting_inquiry_events_no_update BEFORE UPDATE ON meeting_inquiry_events
BEGIN SELECT RAISE(ABORT, 'meeting_inquiry_events is append-only'); END;
CREATE TRIGGER meeting_inquiry_events_no_delete BEFORE DELETE ON meeting_inquiry_events
BEGIN SELECT RAISE(ABORT, 'meeting_inquiry_events is append-only'); END;
