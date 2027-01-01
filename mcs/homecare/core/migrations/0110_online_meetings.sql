CREATE TABLE online_meetings (
    meeting_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    start_time TEXT,
    end_time TEXT,
    link TEXT,
    note TEXT,
    cancelled INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX idx_online_meetings_day ON online_meetings(day);
