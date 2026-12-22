-- Bookkeeping v1.5.0 keeps beside the seeded messages and outbox rows (synthetic values).
INSERT INTO notification_outbox_idempotency(dedupe_key,event_id) VALUES
 ('30190ea813b7cb05d4aca1b74b1291b30944bc13a62237a12a9767e35005d60f',801),
 ('ab27c4c74bbc06fe44fd25954507546cbb9dd31f41229718fd2e864dce9f3d90',802);
INSERT INTO notification_outbox_idempotency_scan(scan_id,last_event_id) VALUES(1,802);
