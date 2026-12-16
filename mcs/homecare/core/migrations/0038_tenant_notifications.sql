-- Tenant-wide notifications, internal staff messages, reactions, bookmarks,
-- task assignments with checklists, snooze support, and notification preferences.
-- All tables live inside homecare.db (never mutating the MCS ledger or snapshot).

CREATE TABLE tenant_messages (
  message_id INTEGER PRIMARY KEY,
  channel TEXT NOT NULL CHECK (channel IN ('general', 'patient', 'direct')),
  patient_id INTEGER REFERENCES patients(patient_id),
  project_id INTEGER CHECK (project_id IS NULL OR project_id > 0),
  mcs_message_id INTEGER CHECK (mcs_message_id IS NULL OR mcs_message_id > 0),
  parent_id INTEGER REFERENCES tenant_messages(message_id),
  title TEXT NOT NULL DEFAULT '' CHECK (length(title) <= 120),
  body TEXT NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 2000),
  priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'important', 'urgent')),
  pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
  needs_resolution INTEGER NOT NULL DEFAULT 0 CHECK (needs_resolution IN (0, 1)),
  resolved_at REAL,
  resolved_by INTEGER REFERENCES staff(staff_id),
  author_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  edited_at REAL,
  version INTEGER NOT NULL DEFAULT 1,
  archived_at REAL,
  archived_by INTEGER REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((archived_at IS NULL) = (archived_by IS NULL)),
  CHECK ((resolved_at IS NULL) = (resolved_by IS NULL))
);
CREATE INDEX tenant_messages_channel ON tenant_messages(channel, archived_at, pinned DESC, created_at DESC);
CREATE INDEX tenant_messages_feed ON tenant_messages(archived_at, parent_id, pinned DESC, updated_at DESC, message_id DESC);
CREATE INDEX tenant_messages_patient ON tenant_messages(patient_id, archived_at, created_at DESC)
  WHERE patient_id IS NOT NULL;
CREATE INDEX tenant_messages_parent ON tenant_messages(parent_id, created_at ASC)
  WHERE parent_id IS NOT NULL;

CREATE TABLE tenant_message_mentions (
  message_id INTEGER NOT NULL REFERENCES tenant_messages(message_id),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  explicit INTEGER NOT NULL DEFAULT 0 CHECK (explicit IN (0, 1)),
  via_name INTEGER NOT NULL DEFAULT 0 CHECK (via_name IN (0, 1)),
  via_duty INTEGER NOT NULL DEFAULT 0 CHECK (via_duty IN (0, 1)),
  via_all INTEGER NOT NULL DEFAULT 0 CHECK (via_all IN (0, 1)),
  PRIMARY KEY (message_id, staff_id)
);
CREATE INDEX tenant_message_mentions_staff ON tenant_message_mentions(staff_id, message_id);

CREATE TABLE tenant_message_acks (
  message_id INTEGER NOT NULL REFERENCES tenant_messages(message_id),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  acked_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  PRIMARY KEY (message_id, staff_id)
);

CREATE TABLE tenant_message_reactions (
  message_id INTEGER NOT NULL REFERENCES tenant_messages(message_id),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  reaction TEXT NOT NULL CHECK (reaction IN ('understood', 'checked', 'thanks', 'working', 'consult')),
  created_at REAL NOT NULL,
  PRIMARY KEY (message_id, staff_id, reaction)
);
CREATE INDEX tenant_message_reactions_msg ON tenant_message_reactions(message_id, created_at ASC);

CREATE TABLE tenant_tasks (
  task_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 160),
  detail TEXT NOT NULL DEFAULT '' CHECK (length(detail) <= 2000),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
  priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
  assignee_staff_id INTEGER REFERENCES staff(staff_id),
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  patient_id INTEGER REFERENCES patients(patient_id),
  project_id INTEGER CHECK (project_id IS NULL OR project_id > 0),
  mcs_message_id INTEGER CHECK (mcs_message_id IS NULL OR mcs_message_id > 0),
  visit_id INTEGER REFERENCES visits(visit_id),
  source_message_id INTEGER REFERENCES tenant_messages(message_id),
  checklist_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(checklist_json)),
  due_date TEXT CHECK (due_date IS NULL OR due_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  due_time TEXT NOT NULL DEFAULT '' CHECK (due_time = '' OR due_time GLOB '[0-2][0-9]:[0-5][0-9]'),
  completed_at REAL,
  completed_by INTEGER REFERENCES staff(staff_id),
  completion_note TEXT NOT NULL DEFAULT '' CHECK (length(completion_note) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX tenant_tasks_status ON tenant_tasks(status, due_date, task_id);
CREATE INDEX tenant_tasks_assignee ON tenant_tasks(assignee_staff_id, status, due_date)
  WHERE assignee_staff_id IS NOT NULL;
CREATE INDEX tenant_tasks_patient ON tenant_tasks(patient_id, status)
  WHERE patient_id IS NOT NULL;
CREATE INDEX tenant_tasks_source_msg ON tenant_tasks(source_message_id)
  WHERE source_message_id IS NOT NULL;

CREATE TABLE tenant_task_comments (
  comment_id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tenant_tasks(task_id),
  author_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  body TEXT NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 1000),
  created_at REAL NOT NULL
);
CREATE INDEX tenant_task_comments_task ON tenant_task_comments(task_id, comment_id);

CREATE TABLE staff_notifications (
  notification_id INTEGER PRIMARY KEY,
  recipient_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  category TEXT NOT NULL CHECK (category IN (
    'mcs_post', 'mcs_urgent', 'message', 'mention',
    'task_assigned', 'task_updated', 'task_overdue', 'task_completed', 'handover'
  )),
  severity TEXT NOT NULL DEFAULT 'normal' CHECK (severity IN ('info', 'normal', 'important', 'urgent')),
  title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 160),
  summary TEXT NOT NULL DEFAULT '' CHECK (length(summary) <= 400),
  os_title TEXT NOT NULL CHECK (length(trim(os_title)) BETWEEN 1 AND 80),
  entity_type TEXT NOT NULL CHECK (entity_type IN ('mcs_message', 'tenant_message', 'tenant_task', 'patient')),
  entity_id INTEGER NOT NULL,
  patient_id INTEGER REFERENCES patients(patient_id),
  project_id INTEGER CHECK (project_id IS NULL OR project_id > 0),
  mcs_message_id INTEGER CHECK (mcs_message_id IS NULL OR mcs_message_id > 0),
  actor_staff_id INTEGER REFERENCES staff(staff_id),
  dedupe_key TEXT NOT NULL CHECK (length(trim(dedupe_key)) BETWEEN 1 AND 200),
  snoozed_until REAL,
  snooze_alerted_at REAL,
  created_at REAL NOT NULL,
  read_at REAL,
  dismissed_at REAL,
  UNIQUE (recipient_staff_id, dedupe_key)
);
CREATE INDEX staff_notifications_inbox ON staff_notifications(recipient_staff_id, dismissed_at, read_at, notification_id DESC);
CREATE INDEX staff_notifications_unread ON staff_notifications(recipient_staff_id, notification_id DESC)
  WHERE read_at IS NULL AND dismissed_at IS NULL;
CREATE INDEX staff_notifications_snooze ON staff_notifications(recipient_staff_id, snoozed_until)
  WHERE dismissed_at IS NULL AND read_at IS NULL AND snoozed_until IS NOT NULL;

CREATE TABLE staff_bookmarks (
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  item_type TEXT NOT NULL CHECK (item_type IN ('notification', 'message', 'task')),
  item_id INTEGER NOT NULL CHECK (item_id > 0),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  created_at REAL NOT NULL,
  PRIMARY KEY (staff_id, item_type, item_id)
);
CREATE INDEX staff_bookmarks_staff ON staff_bookmarks(staff_id, item_type, created_at DESC);

CREATE TABLE staff_notification_prefs (
  staff_id INTEGER PRIMARY KEY REFERENCES staff(staff_id),
  mcs_posts INTEGER NOT NULL DEFAULT 1 CHECK (mcs_posts IN (0, 1)),
  mcs_urgent INTEGER NOT NULL DEFAULT 1 CHECK (mcs_urgent IN (0, 1)),
  mcs_mine_only INTEGER NOT NULL DEFAULT 0 CHECK (mcs_mine_only IN (0, 1)),
  duty_override INTEGER NOT NULL DEFAULT 1 CHECK (duty_override IN (0, 1)),
  messages INTEGER NOT NULL DEFAULT 1 CHECK (messages IN (0, 1)),
  mentions INTEGER NOT NULL DEFAULT 1 CHECK (mentions IN (0, 1)),
  tasks INTEGER NOT NULL DEFAULT 1 CHECK (tasks IN (0, 1)),
  task_overdue INTEGER NOT NULL DEFAULT 1 CHECK (task_overdue IN (0, 1)),
  browser_notify INTEGER NOT NULL DEFAULT 0 CHECK (browser_notify IN (0, 1)),
  quiet_start TEXT NOT NULL DEFAULT '' CHECK (quiet_start = '' OR quiet_start GLOB '[0-2][0-9]:[0-5][0-9]'),
  quiet_end TEXT NOT NULL DEFAULT '' CHECK (quiet_end = '' OR quiet_end GLOB '[0-2][0-9]:[0-5][0-9]'),
  updated_at REAL NOT NULL
);

CREATE TABLE notification_sync_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);
