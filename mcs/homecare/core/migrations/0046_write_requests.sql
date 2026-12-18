-- One answered create per request key from a browser form. A create resent after its answer was lost
-- returns this answer instead of storing the record again. Rows are pruned after a day.
CREATE TABLE write_requests (
  request_key TEXT PRIMARY KEY CHECK (length(request_key) BETWEEN 16 AND 120),
  op TEXT NOT NULL,
  digest TEXT NOT NULL CHECK (length(digest) = 64),
  answer_json TEXT NOT NULL,
  at REAL NOT NULL
);
CREATE INDEX write_requests_time ON write_requests(at);
