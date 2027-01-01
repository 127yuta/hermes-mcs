-- Audit-only schema from the exact v1.5.3 tag b66e16692486a83ecd128d16a257904fa0c8f2eb on an empty in-memory DB.

CREATE TABLE runs(
          run_id INTEGER PRIMARY KEY AUTOINCREMENT,
          started_at REAL, finished_at REAL,
          snapshot_ts INTEGER, status TEXT, error TEXT, kind TEXT DEFAULT 'tick');

CREATE TABLE patients(
          project_id INTEGER PRIMARY KEY,
          project_type TEXT, patient_name TEXT, disease TEXT,
          station_name TEXT, url TEXT, group_id INTEGER, group_name TEXT,
          fetch_state TEXT DEFAULT 'pending',
          fetch_reason TEXT,
          last_complete_fetch REAL,
          last_seen REAL, created_at REAL, initial_import TEXT, coverage_ts INTEGER, history_target INTEGER, karte_id INTEGER, karte_summary_due INTEGER NOT NULL DEFAULT 0, karte_summary_failed_at REAL, is_archived INTEGER NOT NULL DEFAULT 0, history_floor INTEGER, history_page INTEGER DEFAULT 0, probe_mid INTEGER);

CREATE TABLE messages(
          message_id INTEGER PRIMARY KEY,
          project_id INTEGER, parent_id INTEGER,
          sender_id INTEGER, sender_name TEXT, sender_type TEXT,
          profession TEXT, organization TEXT,
          posted_at TEXT, posted_at_ts INTEGER, is_unread INTEGER,
          body_html TEXT, body_text TEXT, body_state TEXT,
          content_hash TEXT, reply_count INTEGER,
          first_seen REAL, updated_seen REAL, notify_age_excluded INTEGER, notified_at REAL);

CREATE TABLE attachments(
          attachment_id INTEGER PRIMARY KEY AUTOINCREMENT,
          message_id INTEGER, file_id TEXT, name TEXT,
          url TEXT, local_path TEXT, bytes INTEGER, sha256 TEXT,
          state TEXT DEFAULT 'pending',
          downloaded_at REAL, created_at REAL, attempts INTEGER DEFAULT 0, next_try REAL, error TEXT);

CREATE TABLE notify_outbox(
          event_id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT, project_id INTEGER,
          payload TEXT,            -- sanitized descriptor, never raw bodies
          state TEXT DEFAULT 'pending',
          attempts INTEGER DEFAULT 0,
          next_try REAL,
          accepted_ref TEXT,
          created_at REAL, updated_at REAL, progress TEXT, route TEXT NOT NULL DEFAULT 'text');

CREATE TABLE read_marks(
          project_id INTEGER, snapshot_ts INTEGER, marked_at REAL,
          status TEXT DEFAULT 'unknown',
          PRIMARY KEY(project_id, snapshot_ts));

CREATE TABLE artifacts(
          artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT, project_id INTEGER, message_id INTEGER,
          content TEXT, model TEXT, meta TEXT,
          created_at REAL);

CREATE TABLE fetch_jobs(
          job_id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT,            -- 'reply' | 'history'
          project_id INTEGER,
          message_id INTEGER DEFAULT 0,   -- 0 for patient-level jobs
          parent_id INTEGER,
          payload TEXT,         -- json extras (since, page cursor, ...)
          state TEXT DEFAULT 'pending',
          attempts INTEGER DEFAULT 0, next_try REAL,
          created_at REAL, updated_at REAL,
          reason_code TEXT,
          UNIQUE(kind, project_id, message_id));

CREATE VIRTUAL TABLE messages_fts
              USING fts5(body_text, sender_name);

CREATE TABLE patient_list_stats(
  project_id INTEGER PRIMARY KEY,
  schema_version INTEGER NOT NULL,
  rollup_artifact_id INTEGER NOT NULL,
  settings_digest TEXT NOT NULL,
  message_count INTEGER NOT NULL,
  latest_at INTEGER,
  requests INTEGER NOT NULL,
  not_found INTEGER NOT NULL,
  unknown INTEGER NOT NULL,
  built_at REAL NOT NULL);

CREATE TABLE patient_signal_stats(
  project_id INTEGER PRIMARY KEY,
  schema_version INTEGER NOT NULL,
  complete_eval_at REAL NOT NULL,
  settings_digest TEXT NOT NULL,
  open_count INTEGER NOT NULL,
  built_at REAL NOT NULL);

CREATE TABLE followup_items(
  item_id TEXT PRIMARY KEY CHECK(length(item_id)=32),
  source_key TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('mention','signal','urgent','task','rx_period','own_unreacted','loop','notify_review')),
  project_id INTEGER NOT NULL,
  message_id INTEGER,
  signal_key TEXT,
  priority INTEGER NOT NULL,
  first_seen_at REAL NOT NULL,
  last_seen_at REAL NOT NULL,
  closed_at REAL,
  opened_at REAL);

CREATE INDEX idx_followup_items_open
  ON followup_items(closed_at,priority,first_seen_at,item_id);

CREATE INDEX idx_followup_items_project
  ON followup_items(project_id,closed_at,priority);

CREATE TABLE message_revisions(
            message_id INTEGER NOT NULL, seq INTEGER NOT NULL,
            content_hash TEXT NOT NULL, prev_content_hash TEXT,
            body_state TEXT NOT NULL, observed_at REAL NOT NULL,
            PRIMARY KEY(message_id,seq));

CREATE TABLE message_metadata(
            message_id INTEGER NOT NULL REFERENCES messages(message_id),
            source TEXT NOT NULL CHECK(source IN ('capture','shadow')),
            content TEXT NOT NULL, checked_at REAL NOT NULL,
            last_error TEXT,
            PRIMARY KEY(message_id,source));

CREATE TABLE message_reaction_actors(
            message_id INTEGER NOT NULL, actor_id INTEGER NOT NULL,
            reaction_type TEXT NOT NULL, profession TEXT,
            observed_at REAL NOT NULL, actor_name TEXT, organization TEXT, removed_at REAL,
            PRIMARY KEY(message_id,actor_id,reaction_type));

CREATE INDEX idx_messages_first_seen ON messages(first_seen);

CREATE TABLE thread_read_marks(
            parent_id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL,
            last_reply_id INTEGER NOT NULL, status TEXT NOT NULL,
            marked_at REAL NOT NULL);

CREATE TABLE message_reaction_actor_fetch(
            message_id INTEGER PRIMARY KEY, complete_at REAL,
            checked_at REAL NOT NULL, last_error TEXT);

CREATE TABLE requests(
  request_id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL, source_message_id INTEGER NOT NULL,
  source_hash TEXT NOT NULL, title TEXT NOT NULL,
  assignee TEXT, due_date TEXT,
  status TEXT NOT NULL CHECK(status IN ('open','in_progress','done','cancelled')),
  revision INTEGER NOT NULL CHECK(revision > 0),
  created_at REAL NOT NULL, updated_at REAL NOT NULL);

CREATE INDEX idx_requests_project ON requests(project_id,request_id);

CREATE TABLE command_receipts(
  command_id TEXT PRIMARY KEY NOT NULL, payload_hash TEXT NOT NULL,
  project_id INTEGER, request_id INTEGER,
  outcome TEXT NOT NULL CHECK(outcome IN ('applied','rejected')),
  receipt_json TEXT NOT NULL, processed_at REAL NOT NULL);

CREATE INDEX idx_receipts_request ON command_receipts(request_id);

CREATE INDEX idx_receipts_processed ON command_receipts(processed_at);

CREATE TABLE snapshot_meta(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  generation_id TEXT NOT NULL, generated_at REAL NOT NULL);

CREATE TABLE notification_cards(
  card_id INTEGER PRIMARY KEY AUTOINCREMENT,
  card_key TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('thread','signal','digest','patient_history')),
  project_id INTEGER,
  root_message_id INTEGER,
  anchor_key TEXT NOT NULL,
  profile TEXT, application_id TEXT, guild_id TEXT, channel_id TEXT,
  transport TEXT NOT NULL DEFAULT 'discord',
  team_id TEXT,
  message_id TEXT, thread_id TEXT,
  thread_state TEXT NOT NULL DEFAULT 'none'
    CHECK(thread_state IN ('none','created','failed','deleted')),
  source_generation INTEGER NOT NULL DEFAULT 1,
  source_fp TEXT,
  presentation_generation INTEGER NOT NULL DEFAULT 1,
  content_fp TEXT,
  ui_revision INTEGER NOT NULL DEFAULT 1,
  desired_render_rev INTEGER NOT NULL DEFAULT 0,
  applied_render_rev INTEGER NOT NULL DEFAULT 0,
  ui_state TEXT,
  delivery_state TEXT NOT NULL DEFAULT 'pending'
    CHECK(delivery_state IN ('pending','delivered','update_failed',
                             'delivery_unknown','message_deleted','revoked')),
  last_delivery_error TEXT,
  revoked_at REAL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  layout INTEGER NOT NULL DEFAULT 1,
  route_id TEXT NOT NULL DEFAULT 'default');

CREATE INDEX idx_ncards_state
  ON notification_cards(delivery_state);

CREATE TABLE notification_intent_batches(
  event_id INTEGER PRIMARY KEY REFERENCES notify_outbox(event_id),
  frozen_payload TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  route_epoch INTEGER NOT NULL,
  transport TEXT NOT NULL DEFAULT 'discord',
  scope_json TEXT,
  sealed_at REAL NOT NULL);

CREATE TABLE notification_intent_cards(
  event_id INTEGER NOT NULL REFERENCES notify_outbox(event_id),
  card_id INTEGER NOT NULL REFERENCES notification_cards(card_id),
  coverage TEXT NOT NULL,
  required_render_rev INTEGER NOT NULL DEFAULT 0,
  delivery_id TEXT REFERENCES notification_renders(delivery_id),
  state TEXT NOT NULL DEFAULT 'pending'
    CHECK(state IN ('pending','delivered','suppressed')),
  PRIMARY KEY(event_id, card_id));

CREATE TABLE notification_outbox_idempotency(
  dedupe_key TEXT PRIMARY KEY,
  event_id INTEGER NOT NULL REFERENCES notify_outbox(event_id));

CREATE TABLE notification_outbox_idempotency_scan(
  scan_id INTEGER PRIMARY KEY CHECK(scan_id=1),
  last_event_id INTEGER NOT NULL);

CREATE INDEX idx_nooutbox_idem_event
  ON notification_outbox_idempotency(event_id);

CREATE INDEX idx_nic_card
  ON notification_intent_cards(card_id, state);

CREATE TABLE notification_renders(
  delivery_id TEXT PRIMARY KEY,
  card_id INTEGER REFERENCES notification_cards(card_id),
  op TEXT NOT NULL CHECK(op IN ('create','update','revoke','notice')),
  render_rev INTEGER NOT NULL,
  manifest_id INTEGER REFERENCES notification_view_manifests(manifest_id),
  route_epoch INTEGER NOT NULL,
  profile TEXT, application_id TEXT, guild_id TEXT, channel_id TEXT,
  transport TEXT NOT NULL DEFAULT 'discord',
  team_id TEXT,
  spec_json TEXT,
  spec_published INTEGER NOT NULL DEFAULT 0,
  first_published_at REAL,
  payload_hash TEXT NOT NULL,
  correlation TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL DEFAULT 'queued'
    CHECK(state IN ('queued','sending','delivered','not_sent',
                    'unknown','held','cancelled')),
  parts_state TEXT NOT NULL DEFAULT 'none',
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  route_id TEXT NOT NULL DEFAULT 'default', intent_event_id INTEGER,
  UNIQUE(card_id, render_rev));

CREATE INDEX idx_nrenders_card
  ON notification_renders(card_id);

CREATE TABLE notification_delivery_attempts(
  attempt_id TEXT PRIMARY KEY,
  delivery_id TEXT NOT NULL REFERENCES notification_renders(delivery_id),
  begin_command_id TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL
    CHECK(state IN ('granted','delivered','not_sent','unknown')),
  message_id TEXT, error_code TEXT,
  worker_id TEXT,
  created_at REAL NOT NULL, finished_at REAL);

CREATE INDEX idx_nattempts_delivery
  ON notification_delivery_attempts(delivery_id);

CREATE TABLE notification_render_parts(
  delivery_id TEXT NOT NULL,
  part_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('card','thread','body_part',
                                    'attachment_part','file_group')),
  idx INTEGER NOT NULL,
  payload_sha256 TEXT, bytes INTEGER, name TEXT, attachment_id INTEGER,
  state TEXT NOT NULL DEFAULT 'pending'
    CHECK(state IN ('pending','delivered','not_sent','unknown','held')),
  remote_id TEXT, error_code TEXT, attempt_id TEXT,
  updated_at REAL, remote_file_id TEXT, prior_remote_id TEXT,
  PRIMARY KEY(delivery_id, part_id));

CREATE TABLE notification_view_manifests(
  manifest_id INTEGER PRIMARY KEY AUTOINCREMENT,
  card_id INTEGER NOT NULL REFERENCES notification_cards(card_id),
  render_rev INTEGER NOT NULL,
  source_generation INTEGER NOT NULL,
  presentation_generation INTEGER NOT NULL,
  digest INTEGER NOT NULL DEFAULT 0,
  shown TEXT NOT NULL,
  invalidated INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL);

CREATE INDEX idx_nmanifests_card
  ON notification_view_manifests(card_id);

CREATE TABLE notification_acknowledgements(
  ack_id INTEGER PRIMARY KEY AUTOINCREMENT,
  card_id INTEGER NOT NULL REFERENCES notification_cards(card_id),
  manifest_id INTEGER NOT NULL REFERENCES notification_view_manifests(manifest_id),
  actor TEXT NOT NULL,
  command_id TEXT NOT NULL UNIQUE,
  receipt_ref TEXT,
  created_at REAL NOT NULL,
  withdrawn_at REAL);

CREATE TABLE notification_triage(
  card_id INTEGER PRIMARY KEY REFERENCES notification_cards(card_id),
  owner TEXT, defer_until REAL,
  state TEXT NOT NULL DEFAULT 'open'
    CHECK(state IN ('open','assigned','deferred')),
  revision INTEGER NOT NULL DEFAULT 0,
  last_actor TEXT, updated_at REAL);

CREATE TABLE patient_day_marks(
  project_id INTEGER NOT NULL,
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  count INTEGER NOT NULL,
  source_refs TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY(project_id,day,kind));

CREATE INDEX idx_patient_day_marks_day ON patient_day_marks(day,project_id);

CREATE TABLE patient_day_marks_state(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL);

CREATE TABLE daily_closings(
  closing_id INTEGER PRIMARY KEY AUTOINCREMENT,
  close_date TEXT NOT NULL,
  version INTEGER NOT NULL,
  actor TEXT NOT NULL,
  command_id TEXT NOT NULL UNIQUE,
  input_hash TEXT NOT NULL,
  counts_json TEXT NOT NULL,
  unconfirmed_json TEXT NOT NULL,
  uncounted_json TEXT NOT NULL,
  at REAL NOT NULL);

CREATE INDEX idx_daily_closings_date ON daily_closings(close_date,version);

CREATE TABLE daily_closing_scopes(
  closing_id INTEGER PRIMARY KEY REFERENCES daily_closings(closing_id),
  project_ids_json TEXT NOT NULL);

CREATE TABLE round_confirmations(
  confirmation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER NOT NULL,
  project_id INTEGER NOT NULL,
  actor TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('confirmed','assigned','deferred_to_summary','external_done')),
  command_id TEXT NOT NULL UNIQUE,
  receipt_ref TEXT,
  at REAL NOT NULL,
  withdrawn_at REAL);

CREATE INDEX idx_round_confirmations_message
  ON round_confirmations(message_id,at);

CREATE TABLE notification_action_tokens(
  token TEXT PRIMARY KEY,
  card_id INTEGER NOT NULL REFERENCES notification_cards(card_id),
  action TEXT NOT NULL,
  params TEXT,
  need_source_gen INTEGER, need_manifest_id INTEGER,
  need_ui_rev INTEGER, need_request_rev INTEGER,
  expires_at REAL NOT NULL, created_at REAL NOT NULL);

CREATE INDEX idx_ntokens_card
  ON notification_action_tokens(card_id);

CREATE INDEX idx_ntokens_expires
  ON notification_action_tokens(expires_at);

CREATE TABLE patient_notify_levels(
  change_id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  level TEXT NOT NULL CHECK(level IN ('all','reduced','digest_only')),
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  changed_at REAL NOT NULL,
  review_after REAL);

CREATE INDEX idx_patient_notify_levels_current
  ON patient_notify_levels(project_id, change_id);

CREATE TABLE notification_meta(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  notify_dirty INTEGER NOT NULL DEFAULT 0);

CREATE TABLE notify_recovery_state(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  last_run_at REAL);

CREATE TABLE notification_restore_holds(
  hold_id INTEGER PRIMARY KEY AUTOINCREMENT,
  card_id INTEGER REFERENCES notification_cards(card_id),
  delivery_id TEXT,
  attempt_id TEXT,
  events_json TEXT,
  reason TEXT NOT NULL,
  scope_json TEXT,
  held_at REAL NOT NULL,
  released_at REAL,
  release_command_id TEXT);

CREATE INDEX idx_nholds_active
  ON notification_restore_holds(card_id, released_at);

CREATE TABLE notification_task_reminders(
  request_id INTEGER NOT NULL,
  stage TEXT NOT NULL CHECK(stage IN ('due','overdue','baseline')),
  due_date TEXT NOT NULL,
  event_id INTEGER,
  created_at REAL NOT NULL,
  PRIMARY KEY(request_id, stage, due_date));

CREATE TRIGGER patient_list_stats_messages_insert
AFTER INSERT ON messages BEGIN
  DELETE FROM patient_list_stats WHERE project_id=NEW.project_id;
END;

CREATE TRIGGER patient_list_stats_messages_update
AFTER UPDATE ON messages WHEN NEW.message_id IS NOT OLD.message_id OR NEW.project_id IS NOT OLD.project_id OR NEW.parent_id IS NOT OLD.parent_id OR NEW.sender_id IS NOT OLD.sender_id OR NEW.sender_name IS NOT OLD.sender_name OR NEW.sender_type IS NOT OLD.sender_type OR NEW.profession IS NOT OLD.profession OR NEW.organization IS NOT OLD.organization OR NEW.posted_at IS NOT OLD.posted_at OR NEW.posted_at_ts IS NOT OLD.posted_at_ts OR NEW.body_html IS NOT OLD.body_html OR NEW.body_text IS NOT OLD.body_text OR NEW.body_state IS NOT OLD.body_state OR NEW.content_hash IS NOT OLD.content_hash OR NEW.reply_count IS NOT OLD.reply_count BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN (NEW.project_id,OLD.project_id);
END;

CREATE TRIGGER patient_list_stats_messages_delete
AFTER DELETE ON messages BEGIN
  DELETE FROM patient_list_stats WHERE project_id=OLD.project_id;
END;

CREATE TRIGGER patient_list_stats_revisions_insert
AFTER INSERT ON message_revisions BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (NEW.message_id));
END;

CREATE TRIGGER patient_list_stats_revisions_update
AFTER UPDATE ON message_revisions BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (NEW.message_id,OLD.message_id));
END;

CREATE TRIGGER patient_list_stats_revisions_delete
AFTER DELETE ON message_revisions BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (OLD.message_id));
END;

CREATE TRIGGER patient_list_stats_attachments_insert
AFTER INSERT ON attachments BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (NEW.message_id));
END;

CREATE TRIGGER patient_list_stats_attachments_update
AFTER UPDATE ON attachments WHEN NEW.message_id IS NOT OLD.message_id OR NEW.file_id IS NOT OLD.file_id OR NEW.name IS NOT OLD.name OR NEW.local_path IS NOT OLD.local_path OR NEW.bytes IS NOT OLD.bytes OR NEW.sha256 IS NOT OLD.sha256 OR NEW.state IS NOT OLD.state OR NEW.downloaded_at IS NOT OLD.downloaded_at BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (NEW.message_id,OLD.message_id));
END;

CREATE TRIGGER patient_list_stats_attachments_delete
AFTER DELETE ON attachments BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (OLD.message_id));
END;

CREATE TRIGGER patient_list_stats_artifacts_insert
AFTER INSERT ON artifacts WHEN NEW.kind IN ('extract_v1','extract_llm','canonical_projection','semantic_facts_v4','loop_candidate','loop_event','loop_relation_rejected','semantic_policy') BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN (NEW.project_id);
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (NEW.message_id));
  DELETE FROM patient_list_stats WHERE NEW.kind='semantic_policy';
END;

CREATE TRIGGER patient_list_stats_artifacts_update
AFTER UPDATE ON artifacts WHEN (NEW.kind IN ('extract_v1','extract_llm','canonical_projection','semantic_facts_v4','loop_candidate','loop_event','loop_relation_rejected','semantic_policy') OR OLD.kind IN ('extract_v1','extract_llm','canonical_projection','semantic_facts_v4','loop_candidate','loop_event','loop_relation_rejected','semantic_policy')) BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN (NEW.project_id,OLD.project_id);
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (NEW.message_id,OLD.message_id));
  DELETE FROM patient_list_stats WHERE (NEW.kind='semantic_policy' OR OLD.kind='semantic_policy');
END;

CREATE TRIGGER patient_list_stats_artifacts_delete
AFTER DELETE ON artifacts WHEN OLD.kind IN ('extract_v1','extract_llm','canonical_projection','semantic_facts_v4','loop_candidate','loop_event','loop_relation_rejected','semantic_policy') BEGIN
  DELETE FROM patient_list_stats WHERE project_id IN (OLD.project_id);
  DELETE FROM patient_list_stats WHERE project_id IN
    (SELECT project_id FROM messages WHERE message_id IN (OLD.message_id));
  DELETE FROM patient_list_stats WHERE OLD.kind='semantic_policy';
END;

CREATE TRIGGER patient_list_stats_rollup_proof_update
AFTER UPDATE ON artifacts WHEN (NEW.kind='patient_rollup' OR OLD.kind='patient_rollup') BEGIN
  DELETE FROM patient_list_stats WHERE rollup_artifact_id IN (NEW.artifact_id,OLD.artifact_id);
END;

CREATE TRIGGER patient_list_stats_rollup_proof_delete
AFTER DELETE ON artifacts WHEN OLD.kind='patient_rollup' BEGIN
  DELETE FROM patient_list_stats WHERE rollup_artifact_id IN (OLD.artifact_id);
END;

CREATE TRIGGER patient_signal_stats_artifacts_insert
AFTER INSERT ON artifacts WHEN NEW.kind='signal_v1' BEGIN
  DELETE FROM patient_signal_stats WHERE project_id IN (NEW.project_id);
END;

CREATE TRIGGER patient_signal_stats_artifacts_update
AFTER UPDATE OF kind,project_id,content,meta ON artifacts WHEN (NEW.kind='signal_v1' OR OLD.kind='signal_v1') AND (NEW.kind IS NOT OLD.kind OR NEW.project_id IS NOT OLD.project_id OR NEW.content IS NOT OLD.content OR NEW.meta IS NOT OLD.meta) BEGIN
  DELETE FROM patient_signal_stats WHERE project_id IN (NEW.project_id,OLD.project_id);
END;

CREATE TRIGGER patient_signal_stats_artifacts_delete
AFTER DELETE ON artifacts WHEN OLD.kind='signal_v1' BEGIN
  DELETE FROM patient_signal_stats WHERE project_id IN (OLD.project_id);
END;

CREATE TABLE message_acquisition(
  seq INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL UNIQUE);

CREATE TABLE message_acquisition_state(
  state_id INTEGER PRIMARY KEY CHECK(state_id=1),
  boundary_message_id INTEGER NOT NULL);

CREATE TRIGGER message_acquisition_insert
AFTER INSERT ON messages BEGIN
  INSERT INTO message_acquisition(message_id) VALUES(NEW.message_id);
END;

CREATE TABLE member_directory_state(
        project_id INTEGER PRIMARY KEY, artifact_id INTEGER, content BLOB, digest TEXT) WITHOUT ROWID;

CREATE TABLE member_directory_missing(
        project_id INTEGER, member_id INTEGER, content BLOB NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(project_id,member_id)) WITHOUT ROWID;

CREATE TRIGGER member_reset AFTER DELETE ON member_directory_state WHEN OLD.project_id>0
            BEGIN DELETE FROM member_directory_missing WHERE project_id=OLD.project_id; END;

CREATE TRIGGER member_account AFTER INSERT ON artifacts WHEN NEW.kind='self_profile_v1'
            AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.artifact_id=(
              SELECT MAX(artifact_id) FROM artifacts WHERE kind='self_profile_v1'
              AND project_id IS NULL AND message_id IS NULL AND artifact_id<NEW.artifact_id)
              AND CASE WHEN json_valid(a.content) THEN CASE
        WHEN json_extract(a.content,'$.sender_id_source')='users/self'
        AND json_type(a.content,'$.sender_id')='integer'
        AND json_extract(a.content,'$.sender_id')>0
        THEN json_extract(a.content,'$.sender_id') END END=CASE WHEN json_valid(NEW.content) THEN CASE
        WHEN json_extract(NEW.content,'$.sender_id_source')='users/self'
        AND json_type(NEW.content,'$.sender_id')='integer'
        AND json_extract(NEW.content,'$.sender_id')>0
        THEN json_extract(NEW.content,'$.sender_id') END END)
            BEGIN DELETE FROM member_directory_state WHERE project_id>=0; END;

CREATE TRIGGER member_room AFTER UPDATE OF project_id,karte_id,project_type,is_archived,fetch_state,fetch_reason
            ON patients WHEN NEW.karte_id IS NOT OLD.karte_id OR NEW.project_id IS NOT OLD.project_id
            OR NEW.project_type IS NOT OLD.project_type OR NEW.is_archived IS NOT OLD.is_archived
            OR COALESCE(NEW.fetch_state='forbidden',0) IS NOT COALESCE(OLD.fetch_state='forbidden',0)
            OR COALESCE(NEW.fetch_reason IN ('forbidden','permission_denied','access_revoked'),0)
               IS NOT COALESCE(OLD.fetch_reason IN ('forbidden','permission_denied','access_revoked'),0)
            BEGIN DELETE FROM member_directory_state WHERE project_id IN (0,OLD.project_id,NEW.project_id); END;

CREATE TRIGGER member_remove AFTER DELETE ON patients
            BEGIN DELETE FROM member_directory_state WHERE project_id IN (0,OLD.project_id); END;

CREATE TRIGGER member_insert AFTER INSERT ON patients
            BEGIN DELETE FROM member_directory_state WHERE project_id=NEW.project_id
            OR (project_id=0 AND NEW.project_type IN ('medical','patient') AND NEW.karte_id>0); END;

CREATE TRIGGER member_census AFTER UPDATE OF patient_name ON patients
            WHEN OLD.patient_name IS NOT NEW.patient_name AND NEW.project_type IN ('medical','patient')
            AND NEW.karte_id>0
            BEGIN DELETE FROM member_directory_state WHERE project_id=0; END;

CREATE INDEX idx_patients_name ON patients(patient_name) WHERE patient_name IS NOT NULL;

CREATE INDEX idx_messages_project_time
            ON messages(project_id, posted_at_ts);

CREATE INDEX idx_messages_team_sender
            ON messages(project_id,sender_id,sender_type,posted_at_ts,message_id);

CREATE TABLE team_post_versions(
          project_id INTEGER NOT NULL, sender_id INTEGER NOT NULL, sender_type TEXT NOT NULL,
          version INTEGER NOT NULL, PRIMARY KEY(project_id,sender_id,sender_type)) WITHOUT ROWID;

CREATE TRIGGER team_post_insert_new AFTER INSERT ON messages
            WHEN NEW.project_id>0 AND NEW.sender_id>0 AND NEW.sender_type<>'' AND EXISTS(SELECT 1 FROM patients WHERE project_id=NEW.project_id AND project_type IN ('medical','patient')) AND EXISTS(SELECT sender_name,organization,profession,posted_at_ts,message_id FROM messages WHERE (project_id,sender_id,sender_type)=(NEW.project_id,NEW.sender_id,NEW.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 AND message_id<>NEW.message_id ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1) AND
              (SELECT 1,sender_name,organization,profession FROM (SELECT sender_name,organization,profession,posted_at_ts,message_id FROM messages WHERE (project_id,sender_id,sender_type)=(NEW.project_id,NEW.sender_id,NEW.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 AND message_id<>NEW.message_id ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)) IS NOT
              (SELECT 1,sender_name,organization,profession FROM messages WHERE (project_id,sender_id,sender_type)=(NEW.project_id,NEW.sender_id,NEW.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)
            BEGIN
              INSERT INTO team_post_versions(project_id,sender_id,sender_type,version) VALUES(NEW.project_id,NEW.sender_id,NEW.sender_type,1)
              ON CONFLICT(project_id,sender_id,sender_type) DO UPDATE SET version=version+1;
            END;

CREATE TRIGGER team_post_delete_old AFTER DELETE ON messages
            WHEN OLD.project_id>0 AND OLD.sender_id>0 AND OLD.sender_type<>'' AND EXISTS(SELECT 1 FROM patients WHERE project_id=OLD.project_id AND project_type IN ('medical','patient')) AND
              (SELECT 1,sender_name,organization,profession FROM (SELECT * FROM (SELECT sender_name,organization,profession,posted_at_ts,message_id FROM messages WHERE (project_id,sender_id,sender_type)=(OLD.project_id,OLD.sender_id,OLD.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1) UNION ALL SELECT OLD.sender_name,OLD.organization,OLD.profession,OLD.posted_at_ts,OLD.message_id WHERE OLD.body_state IS NOT 'deleted' AND typeof(OLD.posted_at_ts)='integer' AND OLD.posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)) IS NOT
              (SELECT 1,sender_name,organization,profession FROM messages WHERE (project_id,sender_id,sender_type)=(OLD.project_id,OLD.sender_id,OLD.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)
            BEGIN
              INSERT INTO team_post_versions(project_id,sender_id,sender_type,version) VALUES(OLD.project_id,OLD.sender_id,OLD.sender_type,1)
              ON CONFLICT(project_id,sender_id,sender_type) DO UPDATE SET version=version+1;
            END;

CREATE TRIGGER team_post_update_old AFTER UPDATE OF project_id,sender_id,sender_type,sender_name,organization,profession,posted_at_ts,message_id,body_state ON messages
            WHEN OLD.project_id>0 AND OLD.sender_id>0 AND OLD.sender_type<>'' AND (OLD.project_id IS NOT NEW.project_id OR OLD.sender_id IS NOT NEW.sender_id OR OLD.sender_type IS NOT NEW.sender_type OR OLD.sender_name IS NOT NEW.sender_name OR OLD.organization IS NOT NEW.organization OR OLD.profession IS NOT NEW.profession OR OLD.posted_at_ts IS NOT NEW.posted_at_ts OR OLD.message_id IS NOT NEW.message_id OR OLD.body_state IS NOT NEW.body_state) AND EXISTS(SELECT 1 FROM patients WHERE project_id=OLD.project_id AND project_type IN ('medical','patient')) AND
              (SELECT 1,sender_name,organization,profession FROM (SELECT * FROM (SELECT sender_name,organization,profession,posted_at_ts,message_id FROM messages WHERE (project_id,sender_id,sender_type)=(OLD.project_id,OLD.sender_id,OLD.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 AND message_id<>NEW.message_id ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1) UNION ALL SELECT OLD.sender_name,OLD.organization,OLD.profession,OLD.posted_at_ts,OLD.message_id WHERE OLD.body_state IS NOT 'deleted' AND typeof(OLD.posted_at_ts)='integer' AND OLD.posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)) IS NOT
              (SELECT 1,sender_name,organization,profession FROM messages WHERE (project_id,sender_id,sender_type)=(OLD.project_id,OLD.sender_id,OLD.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)
            BEGIN
              INSERT INTO team_post_versions(project_id,sender_id,sender_type,version) VALUES(OLD.project_id,OLD.sender_id,OLD.sender_type,1)
              ON CONFLICT(project_id,sender_id,sender_type) DO UPDATE SET version=version+1;
            END;

CREATE TRIGGER team_post_update_new AFTER UPDATE OF project_id,sender_id,sender_type,sender_name,organization,profession,posted_at_ts,message_id,body_state ON messages
            WHEN NEW.project_id>0 AND NEW.sender_id>0 AND NEW.sender_type<>'' AND (OLD.project_id IS NOT NEW.project_id OR OLD.sender_id IS NOT NEW.sender_id OR OLD.sender_type IS NOT NEW.sender_type) AND EXISTS(SELECT 1 FROM patients WHERE project_id=NEW.project_id AND project_type IN ('medical','patient')) AND
              (SELECT 1,sender_name,organization,profession FROM (SELECT sender_name,organization,profession,posted_at_ts,message_id FROM messages WHERE (project_id,sender_id,sender_type)=(NEW.project_id,NEW.sender_id,NEW.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 AND message_id<>NEW.message_id ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)) IS NOT
              (SELECT 1,sender_name,organization,profession FROM messages WHERE (project_id,sender_id,sender_type)=(NEW.project_id,NEW.sender_id,NEW.sender_type) AND body_state IS NOT 'deleted' AND typeof(posted_at_ts)='integer' AND posted_at_ts BETWEEN 1 AND 253402300799 ORDER BY posted_at_ts DESC,message_id DESC LIMIT 1)
            BEGIN
              INSERT INTO team_post_versions(project_id,sender_id,sender_type,version) VALUES(NEW.project_id,NEW.sender_id,NEW.sender_type,1)
              ON CONFLICT(project_id,sender_id,sender_type) DO UPDATE SET version=version+1;
            END;

CREATE INDEX idx_messages_notified
            ON messages(notified_at) WHERE notified_at IS NOT NULL;

CREATE INDEX idx_messages_posted_ts
            ON messages(posted_at_ts);

CREATE INDEX idx_messages_parent
            ON messages(parent_id);

CREATE INDEX idx_messages_thread_time
            ON messages(project_id, COALESCE(parent_id,message_id), posted_at_ts);

CREATE INDEX idx_artifacts_lookup
            ON artifacts(kind, project_id, message_id);

CREATE INDEX idx_requests_source_msg
            ON requests(source_message_id);

CREATE INDEX idx_artifacts_kind_msg
            ON artifacts(kind, message_id);

CREATE INDEX idx_artifacts_kind_created
            ON artifacts(kind, created_at);

CREATE INDEX idx_artifacts_extract_recent
            ON artifacts(kind, artifact_id) WHERE kind='extract_llm';

CREATE INDEX idx_artifacts_extract_probe
            ON artifacts(message_id,
              json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.extract_version'),
              json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.hash'),
              COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.error'),0),
              COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.invalidated'),0),
              json_type(CASE WHEN json_valid(meta) THEN meta END,'$.inference_engine_version'),
              json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.inference_engine_version'),
              json_valid(meta),
              json_valid(content),
              json_type(CASE WHEN json_valid(content) THEN content END),
              json_type(CASE WHEN json_valid(meta) THEN meta END),
              project_id, kind)
            WHERE kind='extract_llm';

CREATE INDEX idx_artifacts_project
            ON artifacts(project_id);

CREATE INDEX idx_artifacts_message
            ON artifacts(message_id) WHERE message_id IS NOT NULL;

CREATE INDEX idx_rollup_jobs_project
            ON fetch_jobs(project_id) WHERE kind IS NOT 'extract_claim';

CREATE INDEX idx_rollup_jobs_message
            ON fetch_jobs(message_id) WHERE kind IS NOT 'extract_claim';

CREATE INDEX idx_semantic_summary_stub ON artifacts(kind, message_id, project_id) WHERE kind='semantic_summary' AND json_valid(meta) AND (json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.output_overlong')=1 OR json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.input_oversize')=1) AND json_type(CASE WHEN json_valid(meta) THEN meta END,'$.summary_meaning_generation') IS NULL;

CREATE INDEX idx_fetch_jobs_pending_due
            ON fetch_jobs(kind, next_try) WHERE state='pending';

CREATE UNIQUE INDEX uq_semantic_intake_hold
            ON artifacts(kind, project_id, model, meta)
            WHERE kind='semantic_intake_hold_v1';

CREATE INDEX idx_semantic_intake_hold_root
            ON artifacts(kind, project_id, model)
            WHERE kind='semantic_intake_hold_v1';

CREATE INDEX idx_semantic_intake_hold_epoch
            ON artifacts(artifact_id)
            WHERE kind='semantic_intake_hold_v1';

CREATE INDEX idx_semantic_intake_hold_project_epoch
            ON artifacts(project_id, artifact_id)
            WHERE kind='semantic_intake_hold_v1';

CREATE INDEX idx_semantic_intake_release_epoch
            ON artifacts(artifact_id)
            WHERE kind IN ('semantic_intake_released_v1','semantic_intake_release_receipt_v1');

CREATE INDEX idx_semantic_intake_release_project_epoch
            ON artifacts(project_id, artifact_id)
            WHERE kind IN ('semantic_intake_released_v1','semantic_intake_release_receipt_v1');

CREATE UNIQUE INDEX uq_semantic_intake_release_request
            ON artifacts(kind, project_id, model)
            WHERE kind='semantic_intake_release_receipt_v1';

CREATE INDEX idx_semantic_intake_unstored_epoch
            ON fetch_jobs(job_id) WHERE kind='semantic_intake_unstored_v1';

CREATE INDEX idx_attachments_pending
            ON attachments(attachment_id) WHERE state='pending';

CREATE INDEX idx_outbox_due_states
            ON notify_outbox(event_id) WHERE state IN ('pending','failed');

CREATE INDEX idx_outbox_kind_created
            ON notify_outbox(kind, created_at);

CREATE INDEX idx_outbox_pending_new_message_due
            ON notify_outbox(kind, next_try)
            WHERE kind='new_messages'
              AND state IN ('pending','failed')
              AND next_try IS NOT NULL;

CREATE INDEX idx_fetch_jobs_failed_recent
            ON fetch_jobs(updated_at, kind) WHERE state='failed';

CREATE UNIQUE INDEX uq_attachments_msg_file
            ON attachments(message_id, file_id);

CREATE INDEX idx_messages_reply_first_seen
            ON messages(first_seen) WHERE parent_id IS NOT NULL;

CREATE INDEX idx_messages_reply_open
            ON messages(parent_id, project_id) WHERE parent_id IS NOT NULL
              AND (body_state IS NULL OR body_state NOT IN ('full','deleted'));

CREATE INDEX idx_nrenders_state_updated
            ON notification_renders(state, updated_at);

CREATE INDEX idx_nrenders_spec_json_gc
            ON notification_renders(updated_at, delivery_id)
            WHERE spec_json IS NOT NULL;

CREATE INDEX idx_nrenders_spec_file_gc
            ON notification_renders(updated_at, delivery_id)
            WHERE state IN ('delivered','not_sent','cancelled')
              AND spec_published=1 AND parts_state!='pending';

CREATE INDEX idx_nrenders_spec_published
            ON notification_renders(delivery_id) WHERE spec_published=1;

CREATE INDEX idx_nparts_pending
            ON notification_render_parts(delivery_id) WHERE state='pending';

CREATE INDEX idx_nparts_state_delivery
            ON notification_render_parts(state, delivery_id);

CREATE INDEX idx_nrenders_state_delivery
            ON notification_renders(state, delivery_id);

CREATE INDEX idx_nrenders_delivered_scope_rev
            ON notification_renders(card_id, transport, profile, application_id,
                                    guild_id, team_id, channel_id, render_rev)
            WHERE state='delivered';

CREATE INDEX idx_nattempts_unsettled_created
            ON notification_delivery_attempts(created_at, delivery_id)
            WHERE state IN ('granted','unknown');

CREATE TRIGGER messages_ai
              AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, body_text, sender_name)
                VALUES (new.message_id, new.body_text, new.sender_name);
              END;

CREATE TRIGGER messages_au
  AFTER UPDATE OF body_text, sender_name ON messages
  WHEN old.body_text IS NOT new.body_text
    OR old.sender_name IS NOT new.sender_name
  BEGIN
    UPDATE messages_fts SET body_text=new.body_text,
      sender_name=new.sender_name
    WHERE rowid=old.message_id;
    INSERT INTO messages_fts(rowid, body_text, sender_name)
    SELECT new.message_id, new.body_text, new.sender_name
    WHERE NOT EXISTS(SELECT 1 FROM messages_fts
                     WHERE rowid=new.message_id);
  END;

PRAGMA user_version = 13;
