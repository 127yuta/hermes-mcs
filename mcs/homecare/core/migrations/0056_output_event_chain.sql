-- Each output record recorded from here on is chained to the one before it, so a later edit or removal shows.
-- Records written earlier stay outside the chain: output_events is append-only and is never rewritten.
CREATE TABLE output_event_chain (
  output_id INTEGER PRIMARY KEY REFERENCES output_events(output_id),
  previous_hash TEXT NOT NULL CHECK (length(previous_hash) = 64),
  entry_hash TEXT NOT NULL CHECK (length(entry_hash) = 64)
);
CREATE TRIGGER output_event_chain_append_only_update BEFORE UPDATE ON output_event_chain
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER output_event_chain_append_only_delete BEFORE DELETE ON output_event_chain
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
