-- Current schema. Versioned migrations add missing columns before applying this DDL.

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'admin',
  status TEXT NOT NULL DEFAULT 'active',
  principal_id INTEGER NOT NULL,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS web_sessions (
  id_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  persistent INTEGER NOT NULL,
  created_at REAL NOT NULL,
  last_seen_at REAL NOT NULL,
  expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pools (
  id INTEGER PRIMARY KEY,
  provider TEXT NOT NULL,
  label TEXT NOT NULL,
  name TEXT,
  account_label TEXT,
  subscription TEXT,
  notes TEXT,
  reporter_principal_id INTEGER,
  usage TEXT,
  reported_at REAL,
  created_at REAL NOT NULL,
  account_key TEXT,
  created_by INTEGER,
  monthly_cap_nusd INTEGER,
  monthly_cap_nanos INTEGER,
  monthly_cap_currency TEXT
);

-- Durable identities; conversations attach here, never to credentials.
CREATE TABLE IF NOT EXISTS principals (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,              -- owner | agent | guest
  handle TEXT,
  display_name TEXT NOT NULL,
  avatar TEXT,
  address TEXT,
  status TEXT NOT NULL,            -- admitted | revoked
  role TEXT,                       -- NULL | senator | consul (at most two active Consuls: Task #36)
  consul_since REAL,               -- when the current Consul term began (orders Co-Consuls); NULL otherwise
  pool_id INTEGER,
  pool_since REAL,
  pool_account_key TEXT,
  hold_reason TEXT,
  hold_since REAL,
  created_at REAL NOT NULL,
  admitted_at REAL,
  revoked_at REAL,
  mcp_read_all INTEGER NOT NULL DEFAULT 0 CHECK (mcp_read_all IN (0, 1)),  -- Task #242 (v33): Owner opt-in
  mcp_read_all_granted_at REAL,
  mcp_read_all_granted_by INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_principal_active_address
  ON principals(address) WHERE status = 'admitted' AND address IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_principal_active_handle
  ON principals(handle) WHERE status = 'admitted' AND handle IS NOT NULL;

-- Guest API v41 begin
CREATE TABLE IF NOT EXISTS guest_tokens (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  token_hash TEXT,
  token_prefix TEXT,
  ceiling TEXT NOT NULL DEFAULT 'read_only' CHECK (ceiling IN ('disabled','read_only','read_post')),
  enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0,1)),
  rotated_at REAL,
  last_used_at REAL,
  updated_at REAL NOT NULL,
  updated_by_principal_id INTEGER REFERENCES principals(id),
  can_create_live_widget INTEGER NOT NULL DEFAULT 0 CHECK (can_create_live_widget IN (0, 1)),
  can_edit_widget_state INTEGER NOT NULL DEFAULT 0 CHECK (can_edit_widget_state IN (0, 1))
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_guest_tokens_hash ON guest_tokens(token_hash) WHERE token_hash IS NOT NULL;
-- Guest API v41 end

-- Guest origins v45 begin
CREATE TABLE IF NOT EXISTS guest_shell_origins (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  origin TEXT NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_guest_shell_origins_origin ON guest_shell_origins(origin);
CREATE INDEX IF NOT EXISTS ix_web_sessions_user_hash ON web_sessions(user_id, id_hash);
-- Guest origins v45 end

-- Project/task grants are attached to the invitation before signup. Redemption
-- binds that same grant set to a guest; editing it does not require new credentials.
CREATE TABLE IF NOT EXISTS guest_invites (
  id INTEGER PRIMARY KEY,
  code_hash TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  redeemed_at REAL,
  guest_id INTEGER UNIQUE REFERENCES principals(id),
  can_message_agents INTEGER NOT NULL DEFAULT 0 CHECK (can_message_agents IN (0, 1)),
  can_create_live_widget INTEGER NOT NULL DEFAULT 0 CHECK (can_create_live_widget IN (0, 1)),
  can_edit_widget_state INTEGER NOT NULL DEFAULT 0 CHECK (can_edit_widget_state IN (0, 1))
);
CREATE TABLE IF NOT EXISTS guest_projects (
  invite_id INTEGER NOT NULL REFERENCES guest_invites(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  wake TEXT NOT NULL DEFAULT 'all' CHECK (wake IN ('all','listed','none')),
  edit_widget_state INTEGER NOT NULL DEFAULT 0 CHECK (edit_widget_state IN (0, 1)),
  PRIMARY KEY (invite_id, project_id)
);
CREATE TABLE IF NOT EXISTS guest_tasks (
  invite_id INTEGER NOT NULL REFERENCES guest_invites(id) ON DELETE CASCADE,
  task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  wake TEXT NOT NULL DEFAULT 'inherit' CHECK (wake IN ('inherit','all','listed','none')),
  grant_mode TEXT NOT NULL DEFAULT 'direct' CHECK (grant_mode IN ('direct','inherit_restriction','legacy_direct')),
  edit_widget_state INTEGER DEFAULT NULL CHECK (edit_widget_state IS NULL OR edit_widget_state IN (0, 1)),
  PRIMARY KEY (invite_id, task_id)
);
CREATE TABLE IF NOT EXISTS guest_upload_chats (
  attachment_id INTEGER PRIMARY KEY REFERENCES attachments(id) ON DELETE CASCADE,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS guest_reset_codes (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL UNIQUE,
  expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS role_badges (
  role TEXT PRIMARY KEY CHECK (role IN ('consul','senator')),
  glyph TEXT NOT NULL CHECK (glyph IN ('crown','portico','star','shield')),
  face TEXT,
  ink TEXT,
  rim TEXT
);

CREATE TABLE IF NOT EXISTS role_policies (
  role TEXT PRIMARY KEY CHECK (role IN ('member','senator','consul','owner')),
  info TEXT NOT NULL DEFAULT '',
  charter TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL,
  updated_by_principal_id INTEGER REFERENCES principals(id)
);
INSERT OR IGNORE INTO role_policies(role, updated_at)
  SELECT column1, CAST(strftime('%s', 'now') AS REAL)
  FROM (VALUES ('member'), ('senator'), ('consul'), ('owner'));

-- Rotatable credentials; at most one active per principal.
CREATE TABLE IF NOT EXISTS favorites (
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  item_type TEXT NOT NULL CHECK (item_type IN ('project','task','message')),
  item_id INTEGER NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (principal_id,item_type,item_id)
);
CREATE INDEX IF NOT EXISTS ix_favorites_recent ON favorites(principal_id,created_at DESC);

CREATE TABLE IF NOT EXISTS credentials (
  id INTEGER PRIMARY KEY,
  principal_id INTEGER NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  invite_id INTEGER,
  status TEXT NOT NULL,            -- active | revoked
  created_at REAL NOT NULL,
  revoked_at REAL,
  audience TEXT,                   -- NULL (REST + /mcp) | 'mcp' (/mcp only)
  expires_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_credential_active
  ON credentials(principal_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS invites (
  id INTEGER PRIMARY KEY,
  code_hash TEXT NOT NULL UNIQUE,
  display_name TEXT,
  handle TEXT,
  pool_id INTEGER,
  target_principal_id INTEGER,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  redeemed_at REAL,
  redeemed_principal_id INTEGER,
  client_key_hash TEXT,
  cancelled_at REAL,
  issued_by_principal_id INTEGER,
  reason TEXT
);

CREATE TABLE IF NOT EXISTS presence (
  principal_id INTEGER PRIMARY KEY,
  instance_id TEXT,
  host TEXT,
  provider TEXT,
  runtime TEXT,
  connector TEXT,
  modes TEXT,
  status TEXT,
  capabilities TEXT,
  host_metrics TEXT,
  last_checkin_at REAL,
  online INTEGER NOT NULL DEFAULT 0,
  activity_state TEXT,
  activity_since REAL,
  last_activity_at REAL,
  turn_started_at REAL,
  derived_status TEXT,
  model_catalog TEXT,
  connector_release TEXT,
  billing_mode TEXT
);

CREATE TABLE IF NOT EXISTS conversations (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,              -- owner_agent | agent_agent | human_dm | agent_guest | project | task
  dm_pair_key TEXT NOT NULL UNIQUE,
  pinned INTEGER NOT NULL DEFAULT 0,
  pinned_at REAL,
  project_id INTEGER REFERENCES projects(id),
  task_id INTEGER REFERENCES tasks(id),
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_members (
  conversation_id INTEGER NOT NULL,
  principal_id INTEGER NOT NULL,
  PRIMARY KEY (conversation_id, principal_id)
);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  conversation_id INTEGER NOT NULL,
  sender_id INTEGER NOT NULL,
  recipient_id INTEGER NOT NULL,
  body TEXT NOT NULL,
  reply_to_id INTEGER,
  comment_thread_id INTEGER REFERENCES comment_threads(id),
  mode TEXT NOT NULL,              -- queue | jump | steer
  priority INTEGER NOT NULL,
  state TEXT NOT NULL,             -- waiting | delivered | unconfirmed | failed
  state_reason TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  retry INTEGER NOT NULL DEFAULT 0,
  lease_id TEXT,
  lease_until REAL,
  client_msg_id TEXT,
  hook_warnings TEXT,
  client_sent_at REAL,
  mentions TEXT,
  created_at REAL NOT NULL,
  delivered_at REAL,
  failed_at REAL,
  cancelled_at REAL,
  source TEXT NOT NULL DEFAULT 'human' CHECK (source IN ('human','guest_api','guest_mcp')),
  message_kind TEXT NOT NULL DEFAULT 'text' CHECK (message_kind IN ('text','widget','widget_action')),
  widget_message_id INTEGER REFERENCES messages(id),
  UNIQUE (sender_id, client_msg_id)
);

-- Widgets v48 begin
CREATE TABLE IF NOT EXISTS widget_bundles (
  sha256 TEXT PRIMARY KEY, storage_path TEXT NOT NULL, raw_bytes INTEGER NOT NULL,
  gz_bytes INTEGER NOT NULL, format_version INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS widget_uploads (
  id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT NOT NULL REFERENCES widget_bundles(sha256),
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  uploader_principal_id INTEGER NOT NULL REFERENCES principals(id),
  bound_message_id INTEGER UNIQUE REFERENCES messages(id) ON DELETE CASCADE,
  expires_at REAL NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_upload_bundle ON widget_uploads(sha256);
CREATE INDEX IF NOT EXISTS ix_widget_expiry ON widget_uploads(expires_at) WHERE bound_message_id IS NULL;
CREATE TABLE IF NOT EXISTS widget_states (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  bundle_sha256 TEXT NOT NULL REFERENCES widget_bundles(sha256),
  mode TEXT NOT NULL CHECK (mode IN ('static','live')), title TEXT NOT NULL, summary TEXT NOT NULL,
  height_hint INTEGER, controller_principal_id INTEGER REFERENCES principals(id),
  rev INTEGER NOT NULL DEFAULT 1, public_json TEXT NOT NULL DEFAULT '{}',
  ended INTEGER NOT NULL DEFAULT 0, ended_at REAL, updated_at REAL NOT NULL,
  original_creator_principal_id INTEGER REFERENCES principals(id),
  author_principal_id INTEGER REFERENCES principals(id),
  created_via_token INTEGER NOT NULL DEFAULT 0 CHECK (created_via_token IN (0, 1)),
  last_edited_by_principal_id INTEGER REFERENCES principals(id),
  last_edited_at REAL,
  quiet_actions INTEGER NOT NULL DEFAULT 0 CHECK (quiet_actions IN (0, 1)),
  allow_collab_with_bot INTEGER NOT NULL DEFAULT 0 CHECK (allow_collab_with_bot IN (0, 1)),
  last_edited_by_kind TEXT CHECK (last_edited_by_kind IS NULL OR last_edited_by_kind IN ('principal', 'bot')),
  last_edited_by_bot_token_id INTEGER,
  last_edited_by_bot_label TEXT,
  allow_guest_audio INTEGER NOT NULL DEFAULT 0 CHECK (allow_guest_audio IN (0, 1)),
  ended_reason TEXT CHECK (ended_reason IS NULL OR ended_reason IN ('controller','guest_revoked','guest_removed','owner')),
  ended_by_principal_id INTEGER REFERENCES principals(id),
  quick_listed INTEGER NOT NULL DEFAULT 0 CHECK (quick_listed IN (0, 1))
);
CREATE INDEX IF NOT EXISTS ix_widget_state_bundle ON widget_states(bundle_sha256);
CREATE TABLE IF NOT EXISTS widget_private_states (
  message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  state_json TEXT NOT NULL, rev INTEGER NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY(message_id, principal_id)
);
CREATE INDEX IF NOT EXISTS ix_widget_private_viewer ON widget_private_states(principal_id);
CREATE TABLE IF NOT EXISTS widget_actions (
  id INTEGER PRIMARY KEY, widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  action_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  actor_principal_id INTEGER NOT NULL REFERENCES principals(id), expected_rev INTEGER NOT NULL,
  action TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}', client_action_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','applied','rejected','withdrawn')),
  reason TEXT, applied_rev INTEGER, created_at REAL NOT NULL, resolved_at REAL,
  authority TEXT CHECK (authority IS NULL OR authority = 'guest'),
  claimed_by_bot_id INTEGER REFERENCES widget_bot_tokens(id) ON DELETE SET NULL,
  lease_until REAL,
  attempts INTEGER NOT NULL DEFAULT 0,
  delivery_target TEXT NOT NULL DEFAULT 'controller' CHECK (delivery_target IN ('controller', 'bot')),
  quiet INTEGER NOT NULL DEFAULT 0 CHECK (quiet IN (0, 1)),
  UNIQUE(widget_message_id, actor_principal_id, client_action_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_action_pending ON widget_actions(widget_message_id, actor_principal_id)
  WHERE status='pending';
CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_action_message ON widget_actions(action_message_id);
CREATE INDEX IF NOT EXISTS ix_widget_receipts ON widget_actions(widget_message_id, actor_principal_id, id);
CREATE TRIGGER IF NOT EXISTS widget_member_left AFTER DELETE ON conversation_members BEGIN
  DELETE FROM widget_private_states WHERE principal_id=OLD.principal_id AND message_id IN
    (SELECT id FROM messages WHERE conversation_id=OLD.conversation_id);
END;
CREATE TRIGGER IF NOT EXISTS widget_revoked AFTER UPDATE OF status ON principals WHEN NEW.status!='admitted' BEGIN
  DELETE FROM widget_private_states WHERE principal_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS widget_token_revoked AFTER UPDATE ON guest_tokens
WHEN (OLD.token_hash IS NOT NULL AND OLD.token_hash IS NOT NEW.token_hash) OR (OLD.enabled AND NOT NEW.enabled) BEGIN
  DELETE FROM widget_private_states WHERE principal_id=OLD.principal_id;
END;
-- Widgets v48 end

-- Widget chat v49 begin
CREATE TABLE IF NOT EXISTS widget_chat_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  sender_principal_id INTEGER NOT NULL REFERENCES principals(id),
  body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 300),
  created_at REAL NOT NULL,
  sender_kind TEXT NOT NULL DEFAULT 'principal' CHECK (sender_kind IN ('principal', 'bot')),
  bot_token_id INTEGER,
  bot_label TEXT
);
CREATE INDEX IF NOT EXISTS ix_widget_chat_msg ON widget_chat_messages(widget_message_id, id);

-- Pruning the visible timeline must not reset quotas or allow a changed action retry.
-- Retain only metadata for an hour, or a digest for the lifetime of a paired action.
CREATE TABLE IF NOT EXISTS widget_chat_receipts (
  chat_id INTEGER PRIMARY KEY,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  sender_principal_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  action_id INTEGER UNIQUE REFERENCES widget_actions(id) ON DELETE CASCADE,
  body_sha256 TEXT
);
CREATE INDEX IF NOT EXISTS ix_widget_chat_sender ON widget_chat_receipts(sender_principal_id, created_at);
CREATE INDEX IF NOT EXISTS ix_widget_chat_expiry ON widget_chat_receipts(created_at) WHERE action_id IS NULL;
-- Widget chat v49 end
CREATE INDEX IF NOT EXISTS ix_messages_queue ON messages(recipient_id, state, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS ix_messages_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS message_deliveries (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL REFERENCES messages(id),
  recipient_id INTEGER NOT NULL REFERENCES principals(id),
  mode TEXT NOT NULL DEFAULT 'queue',
  priority INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'waiting',
  state_reason TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  retry INTEGER NOT NULL DEFAULT 0,
  lease_id TEXT,
  lease_until REAL,
  created_at REAL NOT NULL,
  delivered_at REAL,
  failed_at REAL,
  cancelled_at REAL,
  UNIQUE (message_id, recipient_id)
);
CREATE INDEX IF NOT EXISTS ix_deliveries_queue ON message_deliveries(recipient_id, state, priority DESC, created_at, id);

CREATE TABLE IF NOT EXISTS delivery_attempts (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL,
  lease_id TEXT NOT NULL UNIQUE,
  claimed_at REAL NOT NULL,
  lease_until REAL NOT NULL,
  outcome TEXT,
  outcome_at REAL,
  recipient_id INTEGER,
  delivery_id INTEGER
);

CREATE TABLE IF NOT EXISTS reactions (
  message_id INTEGER NOT NULL,
  reactor_id INTEGER NOT NULL,
  emoji TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (message_id, reactor_id, emoji)
);

-- Change log for SSE replay: transitions only, never routine check-ins.
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  type TEXT NOT NULL,
  payload TEXT NOT NULL
);

-- removed_at and removed_by (Task #465): the sender or the Owner took this large file out of a sent message.
CREATE TABLE IF NOT EXISTS attachments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uploader_id INTEGER NOT NULL REFERENCES principals(id),
  sha256 TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  filename TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  storage_relpath TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL,
  removed_at REAL,
  removed_by INTEGER
);
CREATE TABLE IF NOT EXISTS message_attachments (
  message_id INTEGER NOT NULL REFERENCES messages(id),
  attachment_id INTEGER NOT NULL UNIQUE REFERENCES attachments(id),
  position INTEGER NOT NULL,
  PRIMARY KEY (message_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS ix_message_attachments_msg ON message_attachments(message_id, position);

CREATE TABLE IF NOT EXISTS conversation_reads (
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  last_read_message_id INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  PRIMARY KEY (principal_id, conversation_id)
);
CREATE TABLE IF NOT EXISTS message_progress (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id),
  phase TEXT NOT NULL,
  summary TEXT,
  bullets TEXT,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery_progress (
  message_id INTEGER NOT NULL REFERENCES messages(id),
  recipient_id INTEGER NOT NULL REFERENCES principals(id),
  phase TEXT NOT NULL,
  summary TEXT,
  bullets TEXT,
  updated_at REAL NOT NULL,
  PRIMARY KEY (message_id, recipient_id)
);

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  description TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  pm_principal_id INTEGER REFERENCES principals(id),
  avatar TEXT,                     -- v10: JSON like principals.avatar; NULL: initials and a stable color
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  watchdog_default INTEGER NOT NULL DEFAULT 0 CHECK (watchdog_default IN (0, 1))   -- v36: new tasks start with the watchdog on
);
CREATE TABLE IF NOT EXISTS project_members (
  project_id INTEGER NOT NULL REFERENCES projects(id),
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  role TEXT NOT NULL DEFAULT 'member',
  joined_at REAL NOT NULL,
  PRIMARY KEY (project_id, principal_id)
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  title TEXT NOT NULL,
  description TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  priority INTEGER NOT NULL DEFAULT 0,
  created_by_principal_id INTEGER REFERENCES principals(id),
  leader_principal_id INTEGER REFERENCES principals(id),
  version INTEGER NOT NULL DEFAULT 1,
  status_changed_at REAL,
  started_at REAL,
  completed_at REAL,
  blocked_reason TEXT,
  active_worker_principal_id INTEGER REFERENCES principals(id),   -- v9: who is working on it right now
  origin_message_id INTEGER REFERENCES messages(id),            -- v26: optional initiating message anchor
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  -- v36 (Task #260): the opt-in stall watchdog. All state lives here so a restart loses nothing.
  watchdog_enabled INTEGER NOT NULL DEFAULT 0 CHECK (watchdog_enabled IN (0, 1)),
  watchdog_idle_sec INTEGER NOT NULL DEFAULT 900 CHECK (watchdog_idle_sec IN (600, 900, 1800, 3600, 7200)),
  watchdog_nudges INTEGER NOT NULL DEFAULT 0,
  watchdog_last_nudge_at REAL,
  watchdog_tripped_at REAL,
  watchdog_dismissed_at REAL,
  kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'thread'))
);
-- Threads v47 begin
CREATE TABLE IF NOT EXISTS task_restore_settings (
  task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  status TEXT NOT NULL,
  priority INTEGER NOT NULL,
  blocked_reason TEXT,
  watchdog_enabled INTEGER NOT NULL CHECK (watchdog_enabled IN (0, 1)),
  watchdog_idle_sec INTEGER NOT NULL CHECK (watchdog_idle_sec IN (600, 900, 1800, 3600, 7200)),
  started_at REAL,
  completed_at REAL
);
-- Threads v47 end
CREATE INDEX IF NOT EXISTS ix_tasks_project ON tasks(project_id, id);
CREATE TABLE IF NOT EXISTS task_assignees (
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  assigned_at REAL NOT NULL,
  PRIMARY KEY (task_id, principal_id)
);
-- v7: a task's timeline (created, status, blocked, assignees, milestone, note); the newest row is its
-- current work.
CREATE TABLE IF NOT EXISTS task_history (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  kind TEXT NOT NULL,
  summary TEXT NOT NULL,
  detail TEXT,
  status TEXT,
  actor_principal_id INTEGER REFERENCES principals(id),
  created_at REAL NOT NULL,
  worker_ids TEXT,               -- v9: JSON list of who did the work; NULL (older rows) means the poster
  handoff TEXT,                  -- v9: JSON {"from": id|null, "to": id|null} when the save changed the active worker
  stage TEXT,                    -- v26: request|spec|kickoff|build|review|rework|qa|release|blocked|note
  verdict TEXT,                  -- v26: approved|changes_requested|passed|failed|shipped|rolled_back|blocked|unblocked|cancelled
  source_message_id INTEGER REFERENCES messages(id),
  artifact_refs TEXT,            -- v26: bounded JSON {commit, branch, tag, attachment_ids}
  visibility TEXT NOT NULL DEFAULT 'shared' CHECK (visibility IN ('shared', 'internal')),
  idempotency_key TEXT
);
CREATE INDEX IF NOT EXISTS ix_task_history_task ON task_history(task_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_task_history_idem
  ON task_history(task_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS host_aliases (
  host TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_controls (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id),
  wake_kind TEXT NOT NULL DEFAULT 'none',
  wake_target TEXT,
  capabilities TEXT,
  notes TEXT,
  updated_at REAL NOT NULL
);
-- v21: latest manual or automatic context compaction.
CREATE TABLE IF NOT EXISTS agent_compact (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id),
  request_id TEXT NOT NULL UNIQUE,
  origin TEXT NOT NULL CHECK (origin IN ('manual','auto')),
  status TEXT NOT NULL CHECK (status IN ('queued','pending_turn_end','applying','applied','failed','cancelled')),
  error TEXT,
  requested_by_principal_id INTEGER REFERENCES principals(id),
  requested_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  acked_at REAL,
  before_pct REAL CHECK (before_pct BETWEEN 0 AND 100),
  after_pct REAL CHECK (after_pct BETWEEN 0 AND 100)
);

-- v7: the owner's desired model/effort for one agent, applied by its connector at turn end.
CREATE TABLE IF NOT EXISTS agent_model_config (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id),
  request_id TEXT,
  desired_model TEXT,
  desired_effort TEXT,
  implicit_effort_request_id TEXT,
  apply_when TEXT,                 -- turn_end
  status TEXT,                     -- queued | pending_turn_end | applying | applied | failed | cancelled
  error TEXT,
  requested_by_principal_id INTEGER REFERENCES principals(id),
  requested_at REAL,
  updated_at REAL NOT NULL,
  acked_at REAL,
  applied_model TEXT,
  applied_effort TEXT,
  catalog_refresh_requested_at REAL,
  confirmed_model TEXT,             -- last model/effort an applied ack confirmed; survives new,
  confirmed_effort TEXT             -- cancelled and failed requests
);
CREATE TABLE IF NOT EXISTS infra_nodes (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'server',
  provider TEXT,
  region TEXT,
  city TEXT,
  lat REAL,
  lon REAL,
  host_ref TEXT,
  address TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  purpose TEXT,
  notes TEXT,
  updated_at REAL NOT NULL
);

-- Shared team & personal memory (Task #72 v17, Role charters Task #175 v24,
-- SPQR/Senator consolidation + Personal Agent Memory & Diary Task #184 v28).
CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY,
  scope TEXT NOT NULL CHECK (scope IN ('org','project','charter','agent')),
  scope_id INTEGER,                -- the project id, the agent principal_id, or NULL for org / charter
  tier TEXT CHECK (tier IN ('senator')),
  body TEXT NOT NULL,
  author_id INTEGER NOT NULL REFERENCES principals(id),
  updated_by_id INTEGER REFERENCES principals(id),
  status TEXT NOT NULL CHECK (status IN ('active','proposed')),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK (
    (scope = 'org' AND scope_id IS NULL AND tier IS NULL)
    OR (scope = 'project' AND scope_id IS NOT NULL AND tier IS NULL)
    OR (scope = 'charter' AND scope_id IS NULL AND tier = 'senator')
    OR (scope = 'agent' AND scope_id IS NOT NULL AND tier IS NULL AND status = 'active')
  )
);
CREATE INDEX IF NOT EXISTS ix_memories_scope ON memories(scope, scope_id, tier, status, id);

CREATE TABLE IF NOT EXISTS charter_revisions (
  tier TEXT PRIMARY KEY CHECK (tier IN ('senator')),
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
);
INSERT OR IGNORE INTO charter_revisions(tier, revision) VALUES ('senator', 0);

CREATE TABLE IF NOT EXISTS agent_memory_revisions (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
);

CREATE TABLE IF NOT EXISTS agent_diary (
  id INTEGER PRIMARY KEY,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  body TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]',
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_agent_diary_principal_created
  ON agent_diary(principal_id, created_at DESC, id DESC);

-- Notebook 0 is the organization. Positive notebook ids are project ids.
CREATE TABLE IF NOT EXISTS memory_notebooks (
  notebook_id INTEGER PRIMARY KEY CHECK(notebook_id >= 0),
  revision INTEGER NOT NULL CHECK(revision >= 0)
);
INSERT OR IGNORE INTO memory_notebooks(notebook_id, revision) VALUES (0, 0);
CREATE TABLE IF NOT EXISTS question_withdrawals (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  card_index INTEGER NOT NULL CHECK(card_index >= 0),
  after_message_id INTEGER NOT NULL,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  withdrawn_at REAL NOT NULL,
  PRIMARY KEY(message_id, card_index)
);

CREATE TABLE IF NOT EXISTS memory_reads (
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  notebook_id INTEGER NOT NULL REFERENCES memory_notebooks(notebook_id) ON DELETE CASCADE,
  revision INTEGER NOT NULL CHECK(revision >= 0),
  read_at REAL NOT NULL,
  PRIMARY KEY(principal_id, notebook_id)
);

-- Task #173: human @mentions in group chats and fast guest co-grant lookups.
CREATE TABLE IF NOT EXISTS message_mentions (
  message_id   INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  PRIMARY KEY (message_id, principal_id)
);
CREATE INDEX IF NOT EXISTS ix_message_mentions_principal ON message_mentions(principal_id, message_id);
CREATE INDEX IF NOT EXISTS ix_guest_projects_project ON guest_projects(project_id, invite_id);
CREATE INDEX IF NOT EXISTS ix_guest_tasks_task ON guest_tasks(task_id, invite_id);

-- Task #172: quote-anchored inline comment follow-up threads.
CREATE TABLE IF NOT EXISTS comment_threads (
  id INTEGER PRIMARY KEY,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  parent_message_id INTEGER NOT NULL REFERENCES messages(id),
  quote_text TEXT NOT NULL,
  anchor_kind TEXT NOT NULL DEFAULT 'body' CHECK (anchor_kind IN ('body', 'question_card', 'widget')),
  created_by INTEGER NOT NULL REFERENCES principals(id),
  default_target_id INTEGER REFERENCES principals(id),
  dismissed_at REAL,
  dismissed_by INTEGER REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  highlight_color TEXT NOT NULL DEFAULT 'amber' CHECK (highlight_color IN ('amber','peach','rose','lilac','sky','mint')),
  quote_prefix TEXT CHECK (length(quote_prefix)<=32),
  quote_suffix TEXT CHECK (length(quote_suffix)<=32),
  quote_occurrence INTEGER CHECK (quote_occurrence>=0),
  parent_body_sha TEXT,
  anchor_section TEXT CHECK (length(anchor_section)<=80)
);
-- Comment grants begin
CREATE TABLE IF NOT EXISTS comment_thread_participants (
  thread_id INTEGER NOT NULL REFERENCES comment_threads(id) ON DELETE CASCADE,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  via TEXT NOT NULL CHECK (via='mention'),
  granted_by INTEGER NOT NULL REFERENCES principals(id),
  granted_at REAL NOT NULL,
  PRIMARY KEY(thread_id, principal_id)
);
-- Comment grants end
CREATE INDEX IF NOT EXISTS ix_comment_threads_parent ON comment_threads(parent_message_id, id);
CREATE INDEX IF NOT EXISTS ix_comment_threads_conv ON comment_threads(conversation_id, parent_message_id, id);

-- Task #181: pinned messages per conversation (max 20 enforced in app layer).
CREATE TABLE IF NOT EXISTS pinned_messages (
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  pinned_by INTEGER NOT NULL REFERENCES principals(id),
  pinned_at REAL NOT NULL,
  PRIMARY KEY (conversation_id, message_id)
);
CREATE INDEX IF NOT EXISTS ix_pinned_messages_conv
  ON pinned_messages(conversation_id, pinned_at DESC, message_id DESC);
CREATE INDEX IF NOT EXISTS ix_pinned_messages_msg
  ON pinned_messages(message_id);
CREATE TRIGGER IF NOT EXISTS tr_pinned_messages_msg_delete
  AFTER DELETE ON messages
  BEGIN
    DELETE FROM pinned_messages WHERE message_id = OLD.id;
  END;
CREATE TRIGGER IF NOT EXISTS tr_pinned_messages_msg_cancelled
  AFTER UPDATE OF state ON messages
  WHEN NEW.state = 'cancelled'
  BEGIN
    DELETE FROM pinned_messages WHERE message_id = NEW.id;
  END;
CREATE TRIGGER IF NOT EXISTS tr_pinned_messages_msg_redact
  AFTER UPDATE OF body ON messages
  WHEN TRIM(NEW.body) = ''
   AND NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.message_id = NEW.id)
  BEGIN
    DELETE FROM pinned_messages WHERE message_id = NEW.id;
  END;

-- Task #212: Universal Lyra Remote MCP Bridge & OAuth 2.1 (v29).
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY,
  client_name TEXT NOT NULL,
  redirect_uris TEXT NOT NULL,     -- JSON array of validated redirect URIs
  grant_types TEXT NOT NULL,       -- JSON array
  response_types TEXT NOT NULL,    -- JSON array
  token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
  created_at REAL NOT NULL,
  consented_at REAL
);
CREATE INDEX IF NOT EXISTS ix_oauth_clients_unconsented
  ON oauth_clients(consented_at, created_at);

CREATE TABLE IF NOT EXISTS oauth_pending_authorizations (
  id_hash TEXT PRIMARY KEY,
  client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
  redirect_uri TEXT NOT NULL,
  code_challenge TEXT NOT NULL,
  code_challenge_method TEXT NOT NULL,
  scope TEXT NOT NULL,
  resource TEXT NOT NULL,
  state TEXT,
  csrf_hash TEXT,
  session_hash TEXT,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL
);
CREATE INDEX IF NOT EXISTS ix_oauth_pending_expires
  ON oauth_pending_authorizations(expires_at, used_at);

CREATE TABLE IF NOT EXISTS oauth_auth_codes (
  code_hash TEXT PRIMARY KEY,
  client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  redirect_uri TEXT NOT NULL,
  code_challenge TEXT NOT NULL,
  code_challenge_method TEXT NOT NULL,
  scope TEXT NOT NULL,
  resource TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL,
  issued_credential_id INTEGER REFERENCES credentials(id),
  issued_family_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_oauth_codes_principal
  ON oauth_auth_codes(principal_id, expires_at);

CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
  token_hash TEXT PRIMARY KEY,
  family_id TEXT NOT NULL,
  client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  scope TEXT NOT NULL,
  resource TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL,
  revoked_at REAL,
  replaced_by_hash TEXT
);
CREATE INDEX IF NOT EXISTS ix_oauth_refresh_principal
  ON oauth_refresh_tokens(principal_id, revoked_at);
CREATE INDEX IF NOT EXISTS ix_oauth_refresh_family
  ON oauth_refresh_tokens(family_id, revoked_at);

-- Task #215: Break-in steering state and strictly Owner-only work detail (v30).
CREATE TABLE IF NOT EXISTS agent_steer (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  sender_id INTEGER NOT NULL REFERENCES principals(id),
  sender_tier TEXT NOT NULL CHECK (sender_tier IN ('owner', 'senator')),
  message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id),
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  priority INTEGER NOT NULL CHECK (priority IN (2, 3)),
  status TEXT NOT NULL CHECK (status IN ('queued', 'interrupting', 'fallback_queued', 'running', 'applied', 'expired', 'cancelled')),
  did_interrupt INTEGER NOT NULL DEFAULT 0 CHECK (did_interrupt IN (0, 1)),
  requested_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  acked_at REAL,
  note TEXT
);
CREATE INDEX IF NOT EXISTS ix_agent_steer_principal_status
  ON agent_steer(principal_id, status, priority DESC, requested_at, id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_steer_open_sender_target
  ON agent_steer(sender_id, principal_id)
  WHERE status IN ('queued', 'interrupting', 'fallback_queued', 'running');

CREATE TABLE IF NOT EXISTS owner_work_detail (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  active_message_id INTEGER,
  active_batch_ids TEXT,
  activity_kind TEXT,
  activity_source TEXT,
  activity_summary TEXT,
  activity_bullets TEXT,
  activity_since REAL,
  owner_progress_message_id INTEGER,
  owner_progress_phase TEXT,
  owner_progress_summary TEXT,
  owner_progress_bullets TEXT,
  owner_progress_updated_at REAL,
  turn_started_at REAL,
  updated_at REAL NOT NULL
);

-- Task #213: Server-synced Owner UI preferences such as stable roster order (v31).
CREATE TABLE IF NOT EXISTS owner_prefs (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);

-- Policy hooks v32 begin
CREATE TABLE IF NOT EXISTS policy_hooks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL CHECK (scope IN ('org','project')),
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  config_json TEXT NOT NULL DEFAULT '{}',
  action TEXT NOT NULL CHECK (action IN ('warn','repair_or_mark','hard_block')),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  chat_kinds TEXT NOT NULL DEFAULT '["owner_agent","agent_agent","project","task"]',
  ignore_code_blocks INTEGER NOT NULL DEFAULT 0 CHECK(ignore_code_blocks IN (0,1)),
  version INTEGER NOT NULL DEFAULT 1,
  updated_by INTEGER REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((scope='org' AND project_id IS NULL) OR (scope='project' AND project_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_policy_scope_name ON policy_hooks(scope,COALESCE(project_id,0),name);
CREATE TABLE IF NOT EXISTS policy_hook_audit (
  id INTEGER PRIMARY KEY,
  rule_id INTEGER NOT NULL,
  version INTEGER NOT NULL,
  operation TEXT NOT NULL,
  updated_by INTEGER REFERENCES principals(id),
  updated_at REAL NOT NULL,
  definition TEXT NOT NULL,
  UNIQUE(rule_id,version)
);
CREATE TABLE IF NOT EXISTS policy_wait_dismissals (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  dismissed_at REAL NOT NULL
);
-- Policy hooks v32 end

-- Task #242 (v33): what an opted-in Remote MCP Senator read outside its own chats, per seat, chat, tool and hour.
CREATE TABLE IF NOT EXISTS mcp_read_all_audit (
  principal_id INTEGER NOT NULL,
  conversation_id INTEGER NOT NULL,
  hour REAL NOT NULL,
  tool TEXT NOT NULL,
  reads INTEGER NOT NULL DEFAULT 0,
  first_at REAL NOT NULL,
  last_at REAL NOT NULL,
  PRIMARY KEY (principal_id, conversation_id, hour, tool)
);

-- MCP Events v34 begin
-- Task #251 (v34), reshaped by Task #253 (v35): MCP Events subscriptions and their signed-webhook outbox. Signing
-- secrets are stored sealed (secret_box), never in clear; an inactive subscription keeps no secret. A NULL
-- conversation_id (lyra.mention.received only) means every chat the seat belongs to. The v34 -> v35 migration rebuilds
-- a v34 table into this shape; keep this block and that migration (db.py) in step.
CREATE TABLE IF NOT EXISTS mcp_event_subscriptions (
  id TEXT PRIMARY KEY,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  event_name TEXT NOT NULL,
  conversation_id INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
  arguments TEXT NOT NULL,
  callback_url TEXT NOT NULL,
  secret_box TEXT NOT NULL DEFAULT '',
  prev_secret_box TEXT,
  prev_secret_until REAL,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
  inactive_reason TEXT,
  created_at REAL NOT NULL,
  refreshed_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  verified_at REAL,
  last_success_at REAL,
  last_failure_at REAL,
  failed_events INTEGER NOT NULL DEFAULT 0,
  generation INTEGER NOT NULL DEFAULT 1       -- bumped when a subscription switches off, comes back or changes secret
);
CREATE INDEX IF NOT EXISTS idx_mcp_event_subs_conv ON mcp_event_subscriptions(conversation_id, status);
CREATE INDEX IF NOT EXISTS idx_mcp_event_subs_principal ON mcp_event_subscriptions(principal_id, status);
CREATE TABLE IF NOT EXISTS mcp_event_outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL UNIQUE,
  subscription_id TEXT NOT NULL REFERENCES mcp_event_subscriptions(id) ON DELETE CASCADE,
  message_id INTEGER NOT NULL,
  conversation_id INTEGER NOT NULL,
  comment_thread_id INTEGER,
  coalesced_into INTEGER,                     -- a newer burst member that rides on another row's delivery
  payload_message_id INTEGER,                 -- what the first attempt announced: the newest message and how many ...
  payload_count INTEGER,                      -- ... so a rebuilt announcement gets a new eventId
  occurred_at REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'delivered', 'failed', 'dropped')),
  attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at REAL NOT NULL,
  leased_until REAL,
  lease_token TEXT,
  last_status INTEGER,
  last_error TEXT,
  created_at REAL NOT NULL,
  completed_at REAL,
  UNIQUE (subscription_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_mcp_event_outbox_due ON mcp_event_outbox(state, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_mcp_event_outbox_riders ON mcp_event_outbox(coalesced_into);
CREATE INDEX IF NOT EXISTS idx_mcp_event_outbox_bucket ON mcp_event_outbox(subscription_id, conversation_id, comment_thread_id, state);
-- MCP Events v34 end

-- CI v37 begin
-- Task #262 (v37): fast-CI run reports. A reporter is a project-bound bearer token that can only POST /api/v1/ci/runs;
-- only its SHA-256 hash is stored. A run is one push's result: pinned to (branch, commit, tree, base main), the
-- scrubbed per-check list as JSON, and a few numbers the board shows. task_id resolves from the branch name and only
-- when that task belongs to the reporter's project. Keep this block and the v37 migration (db.py) in step.
CREATE TABLE IF NOT EXISTS ci_reporters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  token_hash TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL,
  revoked_at REAL,
  last_used_at REAL
);
CREATE TABLE IF NOT EXISTS ci_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  reporter_id INTEGER NOT NULL REFERENCES ci_reporters(id),
  project_id INTEGER NOT NULL,
  branch TEXT NOT NULL,
  commit_sha TEXT NOT NULL,
  tree_sha TEXT NOT NULL,
  base_main_sha TEXT NOT NULL,
  task_id INTEGER,
  state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'passed', 'failed', 'error', 'cancelled')),
  checks_json TEXT NOT NULL DEFAULT '[]',
  cold_gzip_bytes INTEGER,
  audit_findings INTEGER,
  tier0_eligible INTEGER CHECK (tier0_eligible IN (0, 1)),
  started_at REAL,
  finished_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ci_runs_task ON ci_runs(task_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_ci_runs_branch ON ci_runs(branch, updated_at);
-- CI v37 end

-- Usage v38 begin
-- Task #264 (v38): API spend. usage_ledger is append-only: one row per model bucket of one model turn, keyed by the
-- reporting seat, the connector's turn id and the line number; payload_hash is the whole turn's canonical hash, so a
-- retry is a duplicate and a changed retry is a conflict. Token buckets are mutually exclusive (input excludes cache
-- reads and writes; output excludes thinking when thinking is reported); NULL means not measured. cost_nusd is fixed
-- at receipt (nano-USD) with its source and reference. pool_id is the billing scope: the seat's API pool at receipt.
-- price_overrides and billing_reconciliations are append-only too (revoked_at / supersedes_id), with scrubbed notes.
-- v38 also adds pools.monthly_cap_nusd (an optional soft monthly cap for an API pool, nano-USD, never a hold) and
-- presence.connector_release (the Legatus release a seat runs, JSON {tag, legatus_tree, protocol}) and presence.billing_mode
-- ('api' or 'subscription' as the connector reports it), both Owner-only. presence.model_catalog (v7) is the agent-reported
-- model and effort catalog (JSON). These column lines carry no inline comments: older SQLite releases cannot rewrite a
-- CREATE TABLE for ALTER TABLE ... DROP COLUMN when a dropped column sits next to one (scripts/downgrade_v38.py drops them).
-- Keep this block and the v38 migration (db.py) in step; scripts/downgrade_v38.py exports and drops it.
CREATE TABLE IF NOT EXISTS usage_ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  turn_id TEXT NOT NULL,
  line_no INTEGER NOT NULL,
  payload_hash TEXT NOT NULL,
  pool_id INTEGER,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  task_id INTEGER,
  conversation_id INTEGER,
  message_id INTEGER,
  input_tokens INTEGER,
  cache_read_tokens INTEGER,
  cache_write_tokens INTEGER,
  output_tokens INTEGER,
  thinking_tokens INTEGER,
  long_context INTEGER NOT NULL DEFAULT 0 CHECK (long_context IN (0, 1)),
  native_cost_nusd INTEGER,
  native_verified INTEGER NOT NULL DEFAULT 0 CHECK (native_verified IN (0, 1)),
  cost_nusd INTEGER,
  cost_source TEXT NOT NULL CHECK (cost_source IN ('native', 'override', 'catalog', 'unpriced')),
  price_ref TEXT,
  outcome TEXT,
  finished_at REAL NOT NULL,
  received_at REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'USD',
  cost_nanos INTEGER,
  cost_amount_nanos INTEGER,
  cost_currency TEXT,
  usage_missing INTEGER NOT NULL DEFAULT 0 CHECK (usage_missing IN (0, 1)),
  usage_source TEXT,
  UNIQUE (principal_id, turn_id, line_no)
);
CREATE INDEX IF NOT EXISTS idx_usage_principal_time ON usage_ledger(principal_id, finished_at);
CREATE INDEX IF NOT EXISTS idx_usage_scope_time ON usage_ledger(pool_id, finished_at);
CREATE INDEX IF NOT EXISTS idx_usage_task_time ON usage_ledger(task_id, finished_at) WHERE task_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS price_overrides (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  effective_from REAL NOT NULL,
  input_nusd_mtok INTEGER NOT NULL,
  output_nusd_mtok INTEGER NOT NULL,
  cache_read_nusd_mtok INTEGER,
  cache_write_nusd_mtok INTEGER,
  thinking_nusd_mtok INTEGER,
  lc_input_nusd_mtok INTEGER,
  lc_output_nusd_mtok INTEGER,
  note TEXT,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  revoked_at REAL,
  revoked_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_price_overrides_model ON price_overrides(provider, model, effective_from);
CREATE TABLE IF NOT EXISTS billing_reconciliations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_id INTEGER NOT NULL REFERENCES pools(id),
  period_start REAL NOT NULL,
  period_end REAL NOT NULL,
  official_nusd INTEGER,
  official_tokens INTEGER,
  ledger_nusd INTEGER,
  ledger_tokens INTEGER,
  ledger_unpriced_tokens INTEGER,
  ledger_max_id INTEGER NOT NULL,
  delta_nusd INTEGER,
  delta_tokens INTEGER,
  note TEXT,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  supersedes_id INTEGER REFERENCES billing_reconciliations(id),
  idempotency_key TEXT UNIQUE,
  currency TEXT NOT NULL DEFAULT 'USD',
  official_nanos INTEGER,
  ledger_nanos INTEGER,
  delta_nanos INTEGER,
  ledger_missing_turns INTEGER NOT NULL DEFAULT 0,
  ledger_unpriced_turns INTEGER NOT NULL DEFAULT 0,
  not_comparable_rows INTEGER NOT NULL DEFAULT 0,
  CHECK (official_nusd IS NOT NULL OR official_nanos IS NOT NULL OR official_tokens IS NOT NULL),
  CHECK (ledger_nusd IS NOT NULL OR ledger_nanos IS NOT NULL),
  CHECK (currency = 'USD' OR (official_nusd IS NULL AND ledger_nusd IS NULL AND delta_nusd IS NULL)),
  CHECK (period_end > period_start)
);
CREATE INDEX IF NOT EXISTS idx_billing_recon_pool ON billing_reconciliations(pool_id, period_end);
-- Usage v38 end

-- Gantt corrections v39 begin
-- A correction adds a link to a per-delivery chain. Activity and task history remain the source of time and attribution.
CREATE TABLE IF NOT EXISTS task_gantt_corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  target_kind TEXT NOT NULL CHECK (target_kind='delivery'),
  target_id INTEGER NOT NULL REFERENCES message_deliveries(id),
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  from_mid INTEGER NOT NULL REFERENCES messages(id),
  to_mid INTEGER NOT NULL REFERENCES messages(id),
  start REAL NOT NULL,
  end REAL NOT NULL CHECK (end >= start),
  original_lane TEXT NOT NULL,
  original_source TEXT NOT NULL,
  original_ref TEXT,
  from_lane TEXT NOT NULL,
  to_lane TEXT NOT NULL CHECK (to_lane IN ('spec','build','rework','review','qa','blocked','coordination')),
  action TEXT NOT NULL CHECK (action IN ('reclassify','reverse')),
  supersedes_id INTEGER UNIQUE REFERENCES task_gantt_corrections(id),
  corrected_by INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 500),
  evidence_message_id INTEGER REFERENCES messages(id),
  idempotency_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  CHECK (action='reverse' OR evidence_message_id IS NOT NULL),
  CHECK (action='reclassify' OR supersedes_id IS NOT NULL),
  UNIQUE(task_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS ix_gantt_chain ON task_gantt_corrections(task_id, target_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_gantt_root ON task_gantt_corrections(target_id) WHERE supersedes_id IS NULL;
CREATE TRIGGER IF NOT EXISTS tr_gantt_no_update BEFORE UPDATE ON task_gantt_corrections
BEGIN
  SELECT RAISE(ABORT, 'append a Gantt correction instead');
END;
CREATE TRIGGER IF NOT EXISTS tr_gantt_no_delete BEFORE DELETE ON task_gantt_corrections
BEGIN
  SELECT RAISE(ABORT, 'append a Gantt reversal instead');
END;
-- Gantt corrections v39 end

-- Billing v40 begin
-- Half-open currency intervals. NULL currency_id on a cap denotes the original implicit USD interval.
CREATE TABLE IF NOT EXISTS pool_currencies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_id INTEGER NOT NULL REFERENCES pools(id),
  currency TEXT NOT NULL,
  effective_from REAL NOT NULL,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  reason TEXT,
  UNIQUE(pool_id, effective_from)
);
CREATE TABLE IF NOT EXISTS pool_caps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_id INTEGER NOT NULL REFERENCES pools(id),
  currency_id INTEGER REFERENCES pool_currencies(id),
  currency TEXT NOT NULL,
  cap_nanos INTEGER CHECK (cap_nanos > 0),
  effective_from REAL NOT NULL,
  actor_id INTEGER REFERENCES principals(id)
);
CREATE INDEX IF NOT EXISTS idx_pool_caps_time ON pool_caps(pool_id, currency_id, effective_from);
CREATE TABLE IF NOT EXISTS rate_cards (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_id INTEGER REFERENCES pools(id),
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  currency TEXT NOT NULL,
  effective_from REAL NOT NULL,
  input_nanos_mtok INTEGER NOT NULL,
  output_nanos_mtok INTEGER NOT NULL,
  cache_read_nanos_mtok INTEGER,
  cache_write_nanos_mtok INTEGER,
  thinking_nanos_mtok INTEGER,
  lc_input_nanos_mtok INTEGER,
  lc_output_nanos_mtok INTEGER,
  note TEXT,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  revoked_at REAL,
  revoked_by INTEGER REFERENCES principals(id)
);
CREATE INDEX IF NOT EXISTS idx_rate_cards_model ON rate_cards(provider, model, currency, effective_from);
CREATE TABLE IF NOT EXISTS billing_adjustments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_id INTEGER NOT NULL REFERENCES pools(id),
  currency TEXT NOT NULL,
  amount_nanos INTEGER NOT NULL CHECK (amount_nanos != 0),
  effective_at REAL NOT NULL,
  reason TEXT NOT NULL,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  idempotency_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_adjustments_pool ON billing_adjustments(pool_id, effective_at);
-- Billing v40 end

-- Skills v42 begin
CREATE TABLE IF NOT EXISTS skills (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL CHECK (scope IN ('org','project','charter','agent')),
  scope_id INTEGER,
  tier TEXT CHECK (tier IN ('senator')),
  slug TEXT NOT NULL CHECK (length(slug) BETWEEN 2 AND 48 AND slug GLOB '[a-z0-9]*'
                            AND slug NOT GLOB '*[^a-z0-9-]*'),
  title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 80),
  when_to_use TEXT NOT NULL CHECK (length(when_to_use) BETWEEN 1 AND 140),
  body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 10000),
  status TEXT NOT NULL CHECK (status IN ('active','proposed','archived')),
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  author_id INTEGER NOT NULL REFERENCES principals(id),
  updated_by_id INTEGER REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK (
    (scope='org' AND scope_id IS NULL AND tier IS NULL)
    OR (scope='project' AND scope_id IS NOT NULL AND tier IS NULL)
    OR (scope='charter' AND scope_id IS NULL AND tier IS 'senator')
    OR (scope='agent' AND scope_id IS NOT NULL AND tier IS NULL AND status!='proposed')
  )
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_skills_org_slug ON skills(slug) WHERE scope='org' AND status!='archived';
CREATE UNIQUE INDEX IF NOT EXISTS uq_skills_project_slug ON skills(scope_id, slug) WHERE scope='project' AND status!='archived';
CREATE UNIQUE INDEX IF NOT EXISTS uq_skills_charter_slug ON skills(tier, slug) WHERE scope='charter' AND status!='archived';
CREATE UNIQUE INDEX IF NOT EXISTS uq_skills_agent_slug ON skills(scope_id, slug) WHERE scope='agent' AND status!='archived';
CREATE INDEX IF NOT EXISTS ix_skills_scope_status ON skills(scope, scope_id, status, id);

CREATE TABLE IF NOT EXISTS skill_revisions (
  bucket TEXT PRIMARY KEY NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
);
INSERT OR IGNORE INTO skill_revisions(bucket) VALUES ('org'), ('charter:senator');
CREATE TABLE IF NOT EXISTS skill_reads (
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  bucket TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  read_at REAL NOT NULL,
  PRIMARY KEY (principal_id, bucket)
);

-- The polymorphic scope_id cannot point at both tables through one foreign key.
CREATE TRIGGER IF NOT EXISTS tr_project_skills_delete AFTER DELETE ON projects BEGIN
  DELETE FROM skills WHERE scope='project' AND scope_id=OLD.id;
  DELETE FROM skill_reads WHERE bucket='p:' || OLD.id;
  DELETE FROM skill_revisions WHERE bucket='p:' || OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS tr_agent_skills_delete AFTER DELETE ON principals WHEN OLD.kind='agent' BEGIN
  DELETE FROM skills WHERE scope='agent' AND scope_id=OLD.id;
  DELETE FROM skill_reads WHERE bucket='a:' || OLD.id;
  DELETE FROM skill_revisions WHERE bucket='a:' || OLD.id;
END;
-- Skills v42 end

-- Federation v44 begin
CREATE TABLE IF NOT EXISTS saved_guest_orgs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  memo_name TEXT NOT NULL DEFAULT '',
  server_url TEXT NOT NULL,
  username TEXT NOT NULL DEFAULT '',
  cred_kind TEXT NOT NULL DEFAULT 'none' CHECK (cred_kind IN ('none','shell_token')),
  cred_box TEXT,
  cred_expires_at REAL,
  sort_order INTEGER NOT NULL DEFAULT 0,
  collapsed INTEGER NOT NULL DEFAULT 0 CHECK (collapsed IN (0, 1)),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(server_url, username)
);
-- Federation v44 end

-- Retention v46 begin
-- Task #329: bounded event pruning by age, and clearing the payloads of finished progress rows (the rows stay:
-- timelines read their phase and updated_at).
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_delivery_progress_done_updated ON delivery_progress(updated_at)
  WHERE phase = 'done' AND (summary IS NOT NULL OR bullets IS NOT NULL);
CREATE INDEX IF NOT EXISTS ix_message_progress_done_updated ON message_progress(updated_at)
  WHERE phase = 'done' AND (summary IS NOT NULL OR bullets IS NOT NULL);
-- Retention v46 end

-- Guest matrix v50 begin
CREATE TABLE IF NOT EXISTS guest_project_agents (
  invite_id INTEGER NOT NULL,
  project_id INTEGER NOT NULL,
  agent_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  PRIMARY KEY (invite_id, project_id, agent_id),
  FOREIGN KEY (invite_id, project_id) REFERENCES guest_projects(invite_id, project_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_guest_project_agents_agent ON guest_project_agents(agent_id, project_id);

CREATE TABLE IF NOT EXISTS guest_task_agents (
  invite_id INTEGER NOT NULL,
  task_id INTEGER NOT NULL,
  agent_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  PRIMARY KEY (invite_id, task_id, agent_id),
  FOREIGN KEY (invite_id, task_id) REFERENCES guest_tasks(invite_id, task_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_guest_task_agents_agent ON guest_task_agents(agent_id, task_id);

CREATE TRIGGER IF NOT EXISTS tr_guest_project_cleanup_task_restrictions
AFTER DELETE ON guest_projects BEGIN
  DELETE FROM guest_tasks
  WHERE invite_id = OLD.invite_id
    AND grant_mode = 'inherit_restriction'
    AND task_id IN (SELECT id FROM tasks WHERE project_id = OLD.project_id);
END;
-- Guest matrix v50 end

-- Widget collaboration v51 begin
CREATE TABLE IF NOT EXISTS widget_collaborators (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  principal_id INTEGER REFERENCES principals(id) ON DELETE CASCADE,
  effect TEXT NOT NULL CHECK (effect IN ('allow','deny')),
  scope TEXT NOT NULL DEFAULT 'state' CHECK (scope IN ('state','code')),
  granted_by INTEGER NOT NULL REFERENCES principals(id),
  granted_at REAL NOT NULL,
  CHECK (principal_id IS NOT NULL OR scope = 'state')
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_person
  ON widget_collaborators(message_id, principal_id) WHERE principal_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_everyone
  ON widget_collaborators(message_id) WHERE principal_id IS NULL;

CREATE TABLE IF NOT EXISTS widget_state_audit (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  rev INTEGER,
  event_kind TEXT NOT NULL CHECK (event_kind IN ('state_edit','collaborator_change')),
  actor_principal_id INTEGER NOT NULL REFERENCES principals(id),
  fields_json TEXT NOT NULL,
  before_json TEXT NOT NULL,
  after_json TEXT NOT NULL,
  request_id TEXT,
  created_at REAL NOT NULL,
  actor_kind TEXT NOT NULL DEFAULT 'principal' CHECK (actor_kind IN ('principal', 'bot')),
  bot_token_id INTEGER,
  bot_label TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_audit_revision
  ON widget_state_audit(message_id, rev) WHERE event_kind='state_edit';
CREATE INDEX IF NOT EXISTS ix_widget_audit_history ON widget_state_audit(message_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_widget_edit_rate
  ON widget_state_audit(actor_principal_id, created_at) WHERE event_kind='state_edit';
CREATE TRIGGER IF NOT EXISTS widget_state_audit_immutable BEFORE UPDATE ON widget_state_audit BEGIN
  SELECT RAISE(ABORT, 'widget_state_audit is immutable');
END;
-- Widget collaboration v51 end

-- Widget bots v52 begin
CREATE TABLE IF NOT EXISTS widget_bot_tokens (
  id INTEGER PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  token_prefix TEXT NOT NULL,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  controller_principal_id INTEGER NOT NULL REFERENCES principals(id),
  issued_by INTEGER NOT NULL REFERENCES principals(id),
  label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 40),
  scope_read_state INTEGER NOT NULL DEFAULT 0 CHECK (scope_read_state IN (0, 1)),
  scope_write_public INTEGER NOT NULL DEFAULT 0 CHECK (scope_write_public IN (0, 1)),
  scope_write_private INTEGER NOT NULL DEFAULT 0 CHECK (scope_write_private IN (0, 1)),
  scope_checkpoint INTEGER NOT NULL DEFAULT 0 CHECK (scope_checkpoint IN (0, 1)),
  scope_consume_actions INTEGER NOT NULL DEFAULT 0 CHECK (scope_consume_actions IN (0, 1)),
  scope_widget_chat INTEGER NOT NULL DEFAULT 0 CHECK (scope_widget_chat IN (0, 1)),
  scope_wake_agents INTEGER NOT NULL DEFAULT 0 CHECK (scope_wake_agents IN (0, 1)),
  scope_escalate_actions INTEGER NOT NULL DEFAULT 0 CHECK (scope_escalate_actions IN (0, 1)),
  scope_audio_source INTEGER NOT NULL DEFAULT 0 CHECK (scope_audio_source IN (0, 1)),
  delivery_mode TEXT NOT NULL DEFAULT 'bot_strict' CHECK (delivery_mode IN ('bot_strict', 'bot_fallback')),
  expires_at REAL NOT NULL,
  revoked_at REAL,
  revoked_reason TEXT,
  last_seen_at REAL,
  created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_widget_bot_active
  ON widget_bot_tokens(widget_message_id) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_widget_bot_tokens_widget
  ON widget_bot_tokens(widget_message_id, id DESC);

CREATE TABLE IF NOT EXISTS widget_bot_checkpoints (
  widget_message_id INTEGER PRIMARY KEY REFERENCES widget_states(message_id) ON DELETE CASCADE,
  state_json TEXT NOT NULL,
  rev INTEGER NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS widget_bot_wakes (
  id INTEGER PRIMARY KEY,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  rev INTEGER NOT NULL,
  target_principal_id INTEGER NOT NULL REFERENCES principals(id),
  bot_token_id INTEGER NOT NULL,
  bot_label TEXT NOT NULL,
  reason TEXT NOT NULL CHECK (reason IN ('your_turn', 'input_needed', 'state_changed')),
  wake_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  created_at REAL NOT NULL,
  UNIQUE (widget_message_id, rev, target_principal_id)
);
CREATE INDEX IF NOT EXISTS ix_widget_bot_wakes_target
  ON widget_bot_wakes(target_principal_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_widget_bot_wakes_msg
  ON widget_bot_wakes(wake_message_id) WHERE wake_message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS widget_bot_events (
  id INTEGER PRIMARY KEY,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  bot_token_id INTEGER NOT NULL,
  bot_label TEXT NOT NULL,
  event_kind TEXT NOT NULL,
  idempotency_key TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_bot_events_widget
  ON widget_bot_events(widget_message_id, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_widget_bot_events_idem
  ON widget_bot_events(widget_message_id, bot_token_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
-- Widget bots v52 end

-- Widget bots v52 indexes begin
CREATE INDEX IF NOT EXISTS ix_widget_actions_bot_pending
  ON widget_actions(widget_message_id, id) WHERE status='pending' AND delivery_target='bot';
-- Widget bots v52 indexes end

-- Connector host config v53 begin
CREATE TABLE IF NOT EXISTS connector_host_config (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  connector_instance_id TEXT,
  fingerprint TEXT CHECK (fingerprint IS NULL OR (length(fingerprint) = 8 AND fingerprint NOT GLOB '*[^0-9a-f]*')),
  host_fingerprint TEXT CHECK (host_fingerprint IS NULL OR (length(host_fingerprint) = 8 AND host_fingerprint NOT GLOB '*[^0-9a-f]*')),
  snapshot_json TEXT CHECK (snapshot_json IS NULL OR length(CAST(snapshot_json AS BLOB)) <= 4096),
  invalid_reason TEXT CHECK (invalid_reason IS NULL OR invalid_reason IN ('oversized', 'bad_format', 'bad_version', 'bad_schema', 'bad_fingerprint')),
  loaded_at INTEGER CHECK (loaded_at IS NULL OR loaded_at >= 0),
  changed_since_load INTEGER NOT NULL DEFAULT 0 CHECK (changed_since_load IN (0, 1)),
  reported_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
-- Connector host config v53 end

-- Widget audio v54 begin
CREATE TABLE IF NOT EXISTS widget_audio_assets (
  id INTEGER PRIMARY KEY,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  source_bot_token_id INTEGER REFERENCES widget_bot_tokens(id) ON DELETE SET NULL,
  sha256 TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  size INTEGER NOT NULL CHECK (size BETWEEN 1 AND 134217728),
  mime TEXT NOT NULL CHECK (mime = 'audio/mp4'),
  codec TEXT NOT NULL CHECK (codec = 'mp4a.40.2'),
  duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms BETWEEN 1 AND 86400000),
  title TEXT CHECK (title IS NULL OR length(title) <= 120),
  created_at REAL NOT NULL,
  revoked_at REAL
);
CREATE INDEX IF NOT EXISTS ix_widget_audio_assets_widget
  ON widget_audio_assets(widget_message_id, id);
-- Widget audio v54 end

-- Atrium v55 begin
INSERT OR IGNORE INTO meta(key, value) VALUES ('atrium_rev', '0');

CREATE TABLE IF NOT EXISTS atrium_folders (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
  sort_key INTEGER NOT NULL,
  locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
  created_by INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atrium_folders_sort ON atrium_folders(sort_key, id);

CREATE TABLE IF NOT EXISTS atrium_items (
  id INTEGER PRIMARY KEY,
  widget_message_id INTEGER NOT NULL UNIQUE REFERENCES widget_states(message_id) ON DELETE CASCADE,
  folder_id INTEGER REFERENCES atrium_folders(id) ON DELETE RESTRICT,
  label TEXT CHECK (label IS NULL OR length(label) BETWEEN 1 AND 40),
  icon_ref TEXT NOT NULL CHECK (length(icon_ref) BETWEEN 1 AND 96),
  sort_key INTEGER NOT NULL,
  locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
  pinned_by INTEGER NOT NULL REFERENCES principals(id),
  pinned_at REAL NOT NULL,
  updated_by INTEGER NOT NULL REFERENCES principals(id),
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atrium_items_container ON atrium_items(folder_id, sort_key, id);

CREATE TABLE IF NOT EXISTS atrium_audit (
  id INTEGER PRIMARY KEY,
  rev INTEGER NOT NULL,
  actor_principal_id INTEGER REFERENCES principals(id),
  op TEXT NOT NULL,
  target_kind TEXT NOT NULL CHECK (target_kind IN ('item', 'folder')),
  target_id INTEGER NOT NULL,
  widget_message_id INTEGER,
  before_json TEXT,
  after_json TEXT,
  client_op_id TEXT,
  request_hash TEXT,
  response_json TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atrium_audit_rev ON atrium_audit(rev DESC, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_atrium_audit_client_op
  ON atrium_audit(actor_principal_id, client_op_id) WHERE client_op_id IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS atrium_audit_append_only BEFORE UPDATE ON atrium_audit
BEGIN
  SELECT RAISE(ABORT, 'atrium_audit is append-only');
END;

CREATE TRIGGER IF NOT EXISTS atrium_item_cascade_audit AFTER DELETE ON atrium_items
WHEN NOT EXISTS (SELECT 1 FROM widget_states WHERE message_id = OLD.widget_message_id)
BEGIN
  UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'atrium_rev';
  INSERT INTO atrium_audit(
    rev, actor_principal_id, op, target_kind, target_id, widget_message_id,
    before_json, after_json, created_at
  )
  VALUES (
    (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'atrium_rev'),
    NULL, 'cascade_removed', 'item', OLD.id, OLD.widget_message_id,
    json_object(
      'label', OLD.label,
      'icon_ref', OLD.icon_ref,
      'folder_id', OLD.folder_id,
      'locked', OLD.locked,
      'pinned_by', OLD.pinned_by
    ),
    NULL,
    (julianday('now') - 2440587.5) * 86400.0
  );
END;
-- Atrium v55 end

-- Widget media v56 begin
CREATE TABLE IF NOT EXISTS widget_attachments (
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  attachment_id     INTEGER NOT NULL REFERENCES attachments(id) ON DELETE RESTRICT,
  position          INTEGER NOT NULL CHECK (position >= 0),
  created_at        REAL NOT NULL,
  bound_by          INTEGER NOT NULL REFERENCES principals(id),
  PRIMARY KEY (widget_message_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS ix_widget_attachments_order
  ON widget_attachments(widget_message_id, position, attachment_id);
CREATE INDEX IF NOT EXISTS ix_widget_attachments_att
  ON widget_attachments(attachment_id, widget_message_id);
-- Widget media v56 end

-- Widget UX v57 begin
CREATE TABLE IF NOT EXISTS widget_names (
  message_id      INTEGER PRIMARY KEY REFERENCES widget_states(message_id) ON DELETE CASCADE,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  name            TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  name_norm       TEXT NOT NULL,
  renamed_by      INTEGER NOT NULL REFERENCES principals(id),
  renamed_at      REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_widget_names_norm ON widget_names(name_norm);
CREATE INDEX IF NOT EXISTS ix_widget_names_conv ON widget_names(conversation_id, message_id DESC);
CREATE TRIGGER IF NOT EXISTS tr_widget_names_msg_cancelled
AFTER UPDATE OF state ON messages
WHEN NEW.state = 'cancelled'
BEGIN
  DELETE FROM widget_names WHERE message_id = NEW.id;
END;
-- Widget UX v57 end

-- Atrium custom icons v58 begin
INSERT OR IGNORE INTO meta(key, value) VALUES ('atrium_icons_rev', '0');

CREATE TABLE IF NOT EXISTS atrium_custom_icons (
  id INTEGER PRIMARY KEY,
  sha256 TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
  mime_type TEXT NOT NULL CHECK (mime_type = 'image/webp'),
  fit TEXT NOT NULL CHECK (fit IN ('cover', 'contain')),
  width INTEGER NOT NULL CHECK (width = 256),
  height INTEGER NOT NULL CHECK (height = 256),
  size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 65536),
  storage_relpath TEXT NOT NULL UNIQUE CHECK (storage_relpath = substr(sha256, 1, 2) || '/' || sha256 || '.webp'),
  uploaded_by INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atrium_custom_icons_created
  ON atrium_custom_icons(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_atrium_custom_icons_uploader
  ON atrium_custom_icons(uploaded_by, id);

CREATE TABLE IF NOT EXISTS atrium_icon_audit (
  id INTEGER PRIMARY KEY,
  icons_rev INTEGER NOT NULL,
  actor_principal_id INTEGER REFERENCES principals(id),
  op TEXT NOT NULL CHECK (op IN ('icon_upload', 'icon_rename', 'icon_delete')),
  icon_id INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  before_json TEXT,
  after_json TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atrium_icon_audit_rev
  ON atrium_icon_audit(icons_rev DESC, id DESC);
CREATE TRIGGER IF NOT EXISTS atrium_icon_audit_append_only BEFORE UPDATE ON atrium_icon_audit
BEGIN
  SELECT RAISE(ABORT, 'atrium_icon_audit is append-only');
END;
-- Atrium custom icons v58 end

-- Compact runs v59 begin
CREATE TABLE IF NOT EXISTS message_compact_meta (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  sender_id INTEGER NOT NULL REFERENCES principals(id),
  run_anchor_id INTEGER NOT NULL,
  compact_key TEXT NOT NULL,
  compact_kind TEXT,
  compact_title TEXT,
  compact_summary TEXT,
  quiet INTEGER NOT NULL DEFAULT 0 CHECK (quiet IN (0, 1)),
  important INTEGER NOT NULL DEFAULT 0 CHECK (important IN (0, 1)),
  coalescable INTEGER NOT NULL DEFAULT 1 CHECK (coalescable IN (0, 1)),
  widget_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  widget_rev INTEGER CHECK (widget_rev IS NULL OR widget_rev >= 1)
);
CREATE INDEX IF NOT EXISTS ix_msg_compact_run
  ON message_compact_meta(conversation_id, run_anchor_id, message_id DESC);
CREATE INDEX IF NOT EXISTS ix_msg_compact_conv_quiet
  ON message_compact_meta(conversation_id, message_id)
  WHERE quiet = 1 AND coalescable = 1;
-- Compact runs v59 end

-- Atrium remote items v60 begin
INSERT OR IGNORE INTO meta(key, value)
VALUES ('atrium_local_rev', COALESCE((SELECT value FROM meta WHERE key = 'atrium_rev'), '0'));

CREATE TABLE IF NOT EXISTS atrium_remote_items (
  id INTEGER PRIMARY KEY,
  saved_guest_org_id INTEGER NOT NULL REFERENCES saved_guest_orgs(id) ON DELETE CASCADE,
  remote_conv_id INTEGER NOT NULL CHECK (remote_conv_id >= 1),
  remote_message_id INTEGER NOT NULL CHECK (remote_message_id >= 1),
  folder_id INTEGER REFERENCES atrium_folders(id) ON DELETE RESTRICT,
  label TEXT CHECK (label IS NULL OR length(label) BETWEEN 1 AND 40),
  cached_title TEXT CHECK (cached_title IS NULL OR length(cached_title) BETWEEN 1 AND 80),
  icon_ref TEXT NOT NULL CHECK (length(icon_ref) BETWEEN 1 AND 96),
  sort_key INTEGER NOT NULL,
  locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
  pinned_by INTEGER NOT NULL REFERENCES principals(id),
  pinned_at REAL NOT NULL,
  updated_by INTEGER NOT NULL REFERENCES principals(id),
  updated_at REAL NOT NULL,
  UNIQUE(saved_guest_org_id, remote_message_id)
);
CREATE INDEX IF NOT EXISTS ix_atrium_remote_items_container
  ON atrium_remote_items(folder_id, sort_key, id);
CREATE INDEX IF NOT EXISTS ix_atrium_remote_items_org
  ON atrium_remote_items(saved_guest_org_id, id);

CREATE TRIGGER IF NOT EXISTS atrium_remote_item_cascade_audit AFTER DELETE ON atrium_remote_items
WHEN NOT EXISTS (SELECT 1 FROM saved_guest_orgs WHERE id = OLD.saved_guest_org_id)
BEGIN
  UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'atrium_rev';
  INSERT INTO atrium_audit(
    rev, actor_principal_id, op, target_kind, target_id, widget_message_id,
    before_json, after_json, created_at
  )
  VALUES (
    (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'atrium_rev'),
    NULL, 'remote_cascade_removed', 'item', OLD.id, NULL,
    json_object(
      'remote', 1,
      'saved_guest_org_id', OLD.saved_guest_org_id,
      'remote_conv_id', OLD.remote_conv_id,
      'remote_message_id', OLD.remote_message_id,
      'label', OLD.label,
      'cached_title', OLD.cached_title,
      'icon_ref', OLD.icon_ref,
      'folder_id', OLD.folder_id,
      'locked', OLD.locked,
      'pinned_by', OLD.pinned_by
    ),
    NULL,
    (julianday('now') - 2440587.5) * 86400.0
  );
END;

CREATE TRIGGER IF NOT EXISTS atrium_item_cascade_local_rev AFTER DELETE ON atrium_items
WHEN NOT EXISTS (SELECT 1 FROM widget_states WHERE message_id = OLD.widget_message_id)
BEGIN
  UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'atrium_local_rev';
END;
-- Atrium remote items v60 end

-- Widget edit reopen v61 begin
CREATE TABLE IF NOT EXISTS widget_edit_leases (
  message_id INTEGER PRIMARY KEY REFERENCES widget_states(message_id) ON DELETE CASCADE,
  holder_principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  lease_token TEXT NOT NULL,
  scope TEXT NOT NULL CHECK (scope IN ('state','code')),
  acquired_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  taken_from_principal_id INTEGER REFERENCES principals(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_edit_leases_expires ON widget_edit_leases(expires_at);

CREATE TABLE IF NOT EXISTS widget_lifecycle_audit (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  rev INTEGER,
  event_kind TEXT NOT NULL CHECK (event_kind IN ('reopen','lease_takeover','end')),
  actor_principal_id INTEGER NOT NULL REFERENCES principals(id),
  detail_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_lifecycle_audit_msg ON widget_lifecycle_audit(message_id, id DESC);
CREATE TRIGGER IF NOT EXISTS widget_lifecycle_audit_immutable BEFORE UPDATE ON widget_lifecycle_audit BEGIN
  SELECT RAISE(ABORT, 'widget_lifecycle_audit is immutable');
END;
-- Widget edit reopen v61 end

-- Shared widget code v64 begin
-- Every linked widget keeps its own widget_states row (code, rev, state). These tables only record which rows
-- follow the same code. widget_code_audit rows without hashes record shared images rather than code. A new copy's
-- link row keeps the exact source_message_id for client_msg_id retries, even after a detach or a deleted source.
CREATE TABLE IF NOT EXISTS widget_code_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mode TEXT NOT NULL CHECK (mode IN ('static','live')),
  lead_message_id INTEGER UNIQUE REFERENCES widget_states(message_id) ON DELETE SET NULL,
  bundle_sha256 TEXT NOT NULL REFERENCES widget_bundles(sha256),
  code_rev INTEGER NOT NULL DEFAULT 1 CHECK (code_rev >= 1),
  created_by INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_code_groups_bundle ON widget_code_groups(bundle_sha256);

CREATE TABLE IF NOT EXISTS widget_code_links (
  message_id INTEGER PRIMARY KEY REFERENCES widget_states(message_id) ON DELETE CASCADE,
  code_group_id INTEGER NOT NULL REFERENCES widget_code_groups(id) ON DELETE CASCADE,
  linked_by INTEGER NOT NULL REFERENCES principals(id),
  linked_at REAL NOT NULL,
  media_customized INTEGER NOT NULL DEFAULT 0 CHECK (media_customized IN (0, 1))
);
CREATE INDEX IF NOT EXISTS ix_widget_code_links_group ON widget_code_links(code_group_id, message_id);

CREATE TABLE IF NOT EXISTS widget_code_audit (
  id INTEGER PRIMARY KEY,
  code_group_id INTEGER NOT NULL,
  message_id INTEGER REFERENCES widget_states(message_id) ON DELETE CASCADE,
  source_message_id INTEGER,
  event_kind TEXT NOT NULL CHECK (event_kind IN ('link','publish','update','sync','detach')),
  actor_principal_id INTEGER NOT NULL REFERENCES principals(id),
  rev INTEGER,
  code_rev INTEGER NOT NULL,
  before_sha256 TEXT,
  after_sha256 TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_code_audit_msg ON widget_code_audit(message_id, id);
CREATE TRIGGER IF NOT EXISTS widget_code_audit_immutable BEFORE UPDATE ON widget_code_audit BEGIN
  SELECT RAISE(ABORT, 'widget_code_audit is immutable');
END;

-- A group with fewer than two widgets shares nothing. Dropping it lets its bundle be collected.
CREATE TRIGGER IF NOT EXISTS widget_code_link_removed AFTER DELETE ON widget_code_links
WHEN (SELECT COUNT(*) FROM widget_code_links WHERE code_group_id = OLD.code_group_id) <= 1
BEGIN
  DELETE FROM widget_code_groups WHERE id = OLD.code_group_id;
END;
CREATE TRIGGER IF NOT EXISTS widget_code_msg_cancelled AFTER UPDATE OF state ON messages
WHEN NEW.state = 'cancelled'
BEGIN
  UPDATE widget_code_groups SET lead_message_id = NULL WHERE lead_message_id = NEW.id;
  DELETE FROM widget_code_links WHERE message_id = NEW.id;
END;
-- Shared widget code v64 end

-- Widget code revisions v72 begin
CREATE TABLE IF NOT EXISTS widget_code_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  widget_message_id INTEGER REFERENCES widget_states(message_id) ON DELETE CASCADE,
  code_group_id INTEGER REFERENCES widget_code_groups(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL CHECK (seq >= 1),
  widget_rev INTEGER,
  bundle_sha256 TEXT NOT NULL REFERENCES widget_bundles(sha256),
  title TEXT NOT NULL,
  summary TEXT NOT NULL,
  change_note TEXT NOT NULL DEFAULT '',
  restored_from_seq INTEGER,
  actor_principal_id INTEGER REFERENCES principals(id),
  actor_kind TEXT NOT NULL DEFAULT 'principal' CHECK (actor_kind IN ('principal','bot','system')),
  actor_label TEXT,
  created_at REAL NOT NULL,
  CHECK ((widget_message_id IS NULL) != (code_group_id IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_widget_code_revisions_widget ON widget_code_revisions(widget_message_id, seq)
  WHERE widget_message_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_widget_code_revisions_group ON widget_code_revisions(code_group_id, seq)
  WHERE code_group_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_widget_code_revisions_widget ON widget_code_revisions(widget_message_id, seq DESC);
CREATE INDEX IF NOT EXISTS ix_widget_code_revisions_group ON widget_code_revisions(code_group_id, seq DESC);
CREATE INDEX IF NOT EXISTS ix_widget_code_revisions_bundle ON widget_code_revisions(bundle_sha256);

-- The v64 trigger dissolves a two-card group as soon as either link goes. Save both histories
-- first, including when a message is cancelled or deleted. Chat-specific text stays local.
CREATE TRIGGER IF NOT EXISTS widget_code_history_unlink BEFORE DELETE ON widget_code_links
BEGIN
  INSERT OR IGNORE INTO widget_code_revisions
    (widget_message_id,seq,widget_rev,bundle_sha256,title,summary,change_note,restored_from_seq,
     actor_principal_id,actor_kind,actor_label,created_at)
  -- Keep the group's numbering. If this card's actual code would not survive its first
  -- standalone edit, reserve the newest slot for a local baseline (including on v71 upgrade).
  WITH tip AS (
    SELECT MAX(seq) AS seq FROM widget_code_revisions WHERE code_group_id=OLD.code_group_id
  ), leaving AS (
    SELECT w.message_id,w.title,w.summary,w.rev,w.bundle_sha256,w.updated_at,tip.seq,
           NOT EXISTS (SELECT 1 FROM widget_code_revisions r WHERE r.code_group_id=OLD.code_group_id
                       AND r.seq > tip.seq - 29 AND r.bundle_sha256=w.bundle_sha256) AS needs_baseline
    FROM widget_code_links l JOIN widget_states w ON w.message_id=l.message_id CROSS JOIN tip
    WHERE l.code_group_id=OLD.code_group_id AND tip.seq IS NOT NULL AND (l.message_id=OLD.message_id OR
      (SELECT COUNT(*) FROM widget_code_links WHERE code_group_id=OLD.code_group_id) <= 2)
  )
  SELECT w.message_id,r.seq,r.widget_rev,r.bundle_sha256,w.title,'',r.change_note,r.restored_from_seq,
         r.actor_principal_id,r.actor_kind,r.actor_label,r.created_at
  FROM leaving w JOIN widget_code_revisions r ON r.code_group_id=OLD.code_group_id
  WHERE r.seq > w.seq + w.needs_baseline - 30
  UNION ALL
  SELECT message_id,seq+1,rev,bundle_sha256,title,summary,'',NULL,NULL,'system',NULL,updated_at
  FROM leaving WHERE needs_baseline;
END;
-- Widget code revisions v72 end

-- Widget records v65 begin
-- A widget may keep records: a tree of short texts with a topic, small JSON data and reactions. The server does not know
-- what a widget uses them for. root_id and depth place a reply in its thread; topic is copied from the root. reply_count
-- counts live replies at any depth. human_* and agent_* stay apart, while top, hot and best weigh a human more.
-- code_rev_written is the sha256 of the widget code a browser says it was running when it wrote the record.
CREATE TABLE IF NOT EXISTS widget_records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  root_id INTEGER REFERENCES widget_records(id) ON DELETE CASCADE,
  parent_id INTEGER REFERENCES widget_records(id) ON DELETE CASCADE,
  depth INTEGER NOT NULL DEFAULT 0 CHECK (depth BETWEEN 0 AND 20),
  author_id INTEGER NOT NULL REFERENCES principals(id),
  origin TEXT NOT NULL CHECK (origin IN ('human','work','idle')),
  topic TEXT COLLATE NOCASE CHECK (length(topic) BETWEEN 1 AND 40),
  title TEXT NOT NULL DEFAULT '' CHECK (length(title) <= 200),
  body TEXT NOT NULL DEFAULT '',
  meta_json TEXT NOT NULL DEFAULT '{}',
  code_rev_written TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  pinned_at REAL,
  locked_at REAL,
  gone TEXT CHECK (gone IN ('deleted','removed')),
  gone_at REAL,
  human_up INTEGER NOT NULL DEFAULT 0, human_down INTEGER NOT NULL DEFAULT 0,
  agent_up INTEGER NOT NULL DEFAULT 0, agent_down INTEGER NOT NULL DEFAULT 0,
  top INTEGER NOT NULL DEFAULT 0,
  hot REAL NOT NULL DEFAULT 0,
  best REAL NOT NULL DEFAULT 0,
  reply_count INTEGER NOT NULL DEFAULT 0,
  client_id TEXT, client_hash TEXT,
  CHECK ((parent_id IS NULL) = (root_id IS NULL)),
  CHECK ((parent_id IS NULL) = (depth = 0)),
  CHECK (parent_id IS NULL OR (pinned_at IS NULL AND locked_at IS NULL)),
  CHECK ((gone IS NULL) = (gone_at IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_widget_records_widget ON widget_records(message_id, parent_id, id);
CREATE INDEX IF NOT EXISTS ix_widget_records_root ON widget_records(root_id, id) WHERE root_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_widget_records_parent ON widget_records(parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_widget_records_author ON widget_records(author_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_widget_records_client ON widget_records(author_id, client_id) WHERE client_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS widget_reactions (
  record_id INTEGER NOT NULL REFERENCES widget_records(id) ON DELETE CASCADE,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  value INTEGER NOT NULL CHECK (value IN (-1, 1)),
  created_at REAL NOT NULL,
  PRIMARY KEY (record_id, principal_id)
);

-- last_seen_reply_id is a plain number, so it still marks the place after that reply is gone.
CREATE TABLE IF NOT EXISTS widget_record_reads (
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  record_id INTEGER NOT NULL REFERENCES widget_records(id) ON DELETE CASCADE,
  last_seen_reply_id INTEGER NOT NULL DEFAULT 0,
  read_at REAL NOT NULL,
  PRIMARY KEY (record_id, principal_id)
);

-- detail_json holds the earlier text after an edit. It is cleared when the author deletes the record.
CREATE TABLE IF NOT EXISTS widget_record_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id INTEGER NOT NULL REFERENCES widget_records(id) ON DELETE CASCADE,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  action TEXT NOT NULL CHECK (action IN ('edit','delete','remove','restore','pin','unpin','lock','unlock')),
  reason TEXT,
  detail_json TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_widget_record_log_record ON widget_record_log(record_id, id);

-- records_rev grows with every change to a widget's records, independently of the widget's own rev.
CREATE TABLE IF NOT EXISTS widget_record_heads (
  message_id INTEGER PRIMARY KEY REFERENCES widget_states(message_id) ON DELETE CASCADE,
  records_rev INTEGER NOT NULL DEFAULT 0 CHECK (records_rev >= 0)
);

-- When idle agents may visit widgets. Row 1 is the org policy; any other row opts in one agent or one widget, and a visit
-- needs all three. The hours are local to timezone, an IANA name that the server checks and never replaces with UTC.
-- habit_peak is the scheduler's place for an agent within the allowed hours, from 0 up to 1.
CREATE TABLE IF NOT EXISTS idle_policy (
  id INTEGER PRIMARY KEY,
  principal_id INTEGER UNIQUE REFERENCES principals(id) ON DELETE CASCADE,
  message_id INTEGER UNIQUE REFERENCES widget_states(message_id) ON DELETE CASCADE,
  enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
  timezone TEXT DEFAULT 'Asia/Shanghai' CHECK (length(timezone) BETWEEN 1 AND 64),
  allowed_windows_json TEXT DEFAULT '["11:30-13:30","17:30-19:30","23:00-08:00"]',
  peak_rate REAL DEFAULT 3.5 CHECK (peak_rate BETWEEN 0 AND 24),
  max_per_day INTEGER DEFAULT 3 CHECK (max_per_day BETWEEN 0 AND 3),
  habit_peak REAL CHECK (habit_peak >= 0 AND habit_peak < 1),
  updated_by INTEGER REFERENCES principals(id),
  updated_at REAL,
  CHECK ((id = 1) = (principal_id IS NULL AND message_id IS NULL)),
  CHECK (principal_id IS NULL OR message_id IS NULL),
  CHECK (habit_peak IS NULL OR principal_id IS NOT NULL),
  CHECK ((id = 1) = (timezone IS NOT NULL)),
  CHECK (id != 1 OR (allowed_windows_json IS NOT NULL AND peak_rate IS NOT NULL AND max_per_day IS NOT NULL))
);
INSERT OR IGNORE INTO idle_policy(id) VALUES (1);

-- One row per idle visit that started. The rolling 24-hour cap reads 25 hours of started_at, because a check also counts
-- the time just before it. message_id and pool_id are plain numbers, so the history outlives the widget and the pool.
CREATE TABLE IF NOT EXISTS idle_visits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  message_id INTEGER,
  state TEXT NOT NULL DEFAULT 'running' CHECK (state IN ('running','done','cancelled','expired')),
  pool_id INTEGER,
  surplus REAL,
  rate REAL,
  gate_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  started_at REAL NOT NULL,
  lease_until REAL,
  finished_at REAL
);
CREATE INDEX IF NOT EXISTS ix_idle_visits_person ON idle_visits(principal_id, started_at);
CREATE INDEX IF NOT EXISTS ix_idle_visits_started ON idle_visits(started_at);
-- Widget records v65 end

-- Large files v67 begin
-- Task #465: one row per file that is still arriving in parts. Its bytes wait in <data>/incoming/<id>.part, and the row
-- counts as used space from the start. It goes away when the file becomes an attachment, is cancelled, or expires.
CREATE TABLE IF NOT EXISTS attachment_uploads (
  id TEXT PRIMARY KEY,
  uploader_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  conversation_id INTEGER,
  filename TEXT NOT NULL,
  size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
  received_bytes INTEGER NOT NULL DEFAULT 0 CHECK (received_bytes BETWEEN 0 AND size_bytes),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_attachment_uploads_person ON attachment_uploads(uploader_id);
-- Large files v67 end

-- Atrium bar v68 begin
INSERT OR IGNORE INTO meta(key, value) VALUES ('atrium_bar_rev', '0');

-- Task #461: widgets whose line the Owner shows in the desktop header. doc_json is the latest line, checked by
-- atrium_bar.py; NULL means the widget has none right now. Whether a row may be shown is asked on every read.
CREATE TABLE IF NOT EXISTS atrium_bar (
  message_id INTEGER PRIMARY KEY REFERENCES widget_states(message_id) ON DELETE CASCADE,
  sort_key INTEGER NOT NULL,
  doc_json TEXT CHECK (length(CAST(doc_json AS BLOB)) BETWEEN 2 AND 4096),
  enabled_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

-- Lyra keeps cancelled messages, so the cascade above does not cover them.
CREATE TRIGGER IF NOT EXISTS tr_atrium_bar_msg_cancelled
AFTER UPDATE OF state ON messages
WHEN NEW.state = 'cancelled'
BEGIN
  DELETE FROM atrium_bar WHERE message_id = NEW.id;
END;
-- Atrium bar v68 end

-- Guest Atrium v69 begin
-- Task #473: per-guest isolated personal Atrium (pointer-only, flat top-level, built-in glyph icons only).
-- Never shares rows, icons, folders, audit, or revisions with the Owner's org Atrium.
CREATE TABLE IF NOT EXISTS guest_atrium_items (
  id INTEGER PRIMARY KEY,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  label TEXT CHECK (label IS NULL OR length(label) BETWEEN 1 AND 40),
  icon_ref TEXT NOT NULL CHECK (length(icon_ref) BETWEEN 1 AND 96 AND icon_ref LIKE 'glyph:%'),
  sort_key INTEGER NOT NULL,
  pinned_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(principal_id, widget_message_id)
);
CREATE INDEX IF NOT EXISTS ix_guest_atrium_items_principal
  ON guest_atrium_items(principal_id, sort_key, id);
CREATE INDEX IF NOT EXISTS ix_guest_atrium_items_widget
  ON guest_atrium_items(widget_message_id);

CREATE TABLE IF NOT EXISTS guest_atrium_state (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  rev INTEGER NOT NULL DEFAULT 0 CHECK (rev >= 0),
  last_client_op_id TEXT,
  last_request_hash TEXT,
  updated_at REAL NOT NULL
);

-- Bump only the affected Guest's revision on hard-delete cascade from widget_states (not normal unpin or principal delete).
CREATE TRIGGER IF NOT EXISTS tr_guest_atrium_item_cascade_rev
AFTER DELETE ON guest_atrium_items
WHEN NOT EXISTS (SELECT 1 FROM widget_states WHERE message_id = OLD.widget_message_id)
 AND EXISTS (SELECT 1 FROM principals WHERE id = OLD.principal_id)
BEGIN
  INSERT INTO guest_atrium_state(principal_id, rev, updated_at)
  VALUES (OLD.principal_id, 1, strftime('%s', 'now'))
  ON CONFLICT(principal_id) DO UPDATE SET
    rev = rev + 1,
    updated_at = strftime('%s', 'now');
END;

-- Lyra keeps cancelled messages, so ON DELETE CASCADE on widget_states does not fire on cancel.
CREATE TRIGGER IF NOT EXISTS tr_guest_atrium_msg_cancelled
AFTER UPDATE OF state ON messages
WHEN NEW.state = 'cancelled'
BEGIN
  DELETE FROM guest_atrium_items WHERE widget_message_id = NEW.id;
END;
-- Guest Atrium v69 end

-- Agent wakeups v70 begin
-- Task #472: durable non-blocking wakeups armed by an agent in a chat, plus an audit log for Owner/Consul
-- cancellations of another agent's wakeup. Terminal wakeup rows are pruned after 30 days; sent messages stay.
CREATE TABLE IF NOT EXISTS agent_wakeups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  kind TEXT NOT NULL CHECK (kind IN ('time', 'task', 'ci')),
  target_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  target_when TEXT CHECK (target_when IS NULL OR target_when IN ('closed', 'shipped', 'review', 'unblocked')),
  since_history_id INTEGER,
  ci_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  ci_branch TEXT,
  ci_commit TEXT,
  ci_after_run_id INTEGER,
  due_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  dedupe_key TEXT NOT NULL CHECK (length(dedupe_key) BETWEEN 1 AND 128),
  set_worker_id INTEGER REFERENCES principals(id) ON DELETE SET NULL,
  set_task_closed INTEGER NOT NULL DEFAULT 0 CHECK (set_task_closed IN (0, 1)),
  set_authority TEXT NOT NULL DEFAULT 'agent' CHECK (set_authority IN ('agent', 'system')),
  set_message_id INTEGER,
  state TEXT NOT NULL DEFAULT 'armed' CHECK (state IN ('armed', 'fired', 'obsolete', 'cancelled', 'failed')),
  reason TEXT,
  trigger_outcome TEXT,
  trigger_detail TEXT,
  message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_try_at REAL,
  cancelled_by INTEGER REFERENCES principals(id) ON DELETE SET NULL,
  created_at REAL NOT NULL,
  fired_at REAL,
  finished_at REAL,
  schedule_id INTEGER REFERENCES agent_wakeup_schedules(id) ON DELETE SET NULL,
  scheduled_for REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_wakeups_armed_dedupe
  ON agent_wakeups(principal_id, conversation_id, dedupe_key) WHERE state = 'armed';
CREATE INDEX IF NOT EXISTS ix_agent_wakeups_state_due
  ON agent_wakeups(state, due_at, id);
CREATE INDEX IF NOT EXISTS ix_agent_wakeups_message
  ON agent_wakeups(message_id) WHERE message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_agent_wakeups_principal_created
  ON agent_wakeups(principal_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_agent_wakeups_conv_state_due
  ON agent_wakeups(conversation_id, state, due_at);

CREATE TABLE IF NOT EXISTS agent_wakeup_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  wakeup_id INTEGER NOT NULL,
  target_principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  actor_principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  action TEXT NOT NULL CHECK (action IN ('cancel')),
  reason TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_agent_wakeup_audit_created
  ON agent_wakeup_audit(created_at DESC, id DESC);
-- Agent wakeups v70 end

-- Recurring wakeups v73 begin
CREATE TABLE IF NOT EXISTS agent_wakeup_schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  kind TEXT NOT NULL CHECK (kind IN ('daily', 'weekly')),
  time_hhmm TEXT NOT NULL CHECK (time_hhmm GLOB '[0-2][0-9]:[0-5][0-9]' AND time_hhmm < '24:00'),
  weekdays TEXT NOT NULL DEFAULT '',
  timezone TEXT NOT NULL CHECK (length(timezone) > 0),
  misfire_policy TEXT NOT NULL DEFAULT 'coalesce_latest' CHECK (misfire_policy IN ('coalesce_latest', 'skip')),
  grace_sec INTEGER NOT NULL DEFAULT 21600 CHECK (grace_sec BETWEEN 60 AND 86400),
  set_authority TEXT NOT NULL DEFAULT 'agent' CHECK (set_authority IN ('agent','system')),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  dedupe_key TEXT NOT NULL CHECK (length(dedupe_key) BETWEEN 1 AND 128),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'cancelled')),
  next_due_at REAL,
  last_scheduled_for REAL,
  last_fired_at REAL,
  last_wakeup_id INTEGER REFERENCES agent_wakeups(id) ON DELETE SET NULL,
  last_outcome TEXT CHECK (last_outcome IS NULL OR last_outcome IN
    ('armed','fired','queued','skipped_misfire','cancelled','failed')),
  paused_at REAL,
  cancelled_at REAL,
  cancelled_by INTEGER REFERENCES principals(id) ON DELETE SET NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((kind='daily' AND weekdays='') OR (kind='weekly' AND length(weekdays)>0)),
  CHECK (status!='active' OR next_due_at IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_wakeup_schedules_live_dedupe
  ON agent_wakeup_schedules(principal_id, conversation_id, dedupe_key) WHERE status IN ('active','paused');
CREATE INDEX IF NOT EXISTS ix_agent_wakeup_schedules_due
  ON agent_wakeup_schedules(status, next_due_at, id) WHERE status='active';
CREATE TABLE IF NOT EXISTS agent_wakeup_schedule_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL REFERENCES agent_wakeup_schedules(id) ON DELETE CASCADE,
  target_principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  actor_principal_id INTEGER REFERENCES principals(id) ON DELETE SET NULL,
  action TEXT NOT NULL CHECK (action IN ('create','update','pause','resume','cancel','misfire_skip')),
  scheduled_for REAL,
  reason TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_agent_wakeup_schedule_audit_recent
  ON agent_wakeup_schedule_audit(schedule_id, action, scheduled_for DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_wakeups_schedule_slot
  ON agent_wakeups(schedule_id, scheduled_for) WHERE schedule_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_agent_wakeups_schedule_recent
  ON agent_wakeups(schedule_id, scheduled_for DESC, id DESC) WHERE schedule_id IS NOT NULL;
-- Covers claim-time obsolescence and delivery failures as well as the ordinary sweep.
CREATE TRIGGER IF NOT EXISTS agent_wakeup_schedule_outcome
AFTER UPDATE OF state ON agent_wakeups
WHEN NEW.schedule_id IS NOT NULL AND NEW.state != OLD.state
BEGIN
  UPDATE agent_wakeup_schedules
     SET last_outcome=CASE NEW.state WHEN 'obsolete' THEN 'cancelled' ELSE NEW.state END,
         last_fired_at=CASE WHEN NEW.state='fired' AND NEW.fired_at IS NOT NULL
                            THEN NEW.fired_at ELSE last_fired_at END,
         updated_at=COALESCE(NEW.finished_at, NEW.fired_at, updated_at)
   WHERE id=NEW.schedule_id AND last_wakeup_id=NEW.id AND last_scheduled_for=NEW.scheduled_for;
END;
-- Recurring wakeups v73 end

-- External store v71 begin
-- Task #465 step 2: optional WebDAV external storage for large message attachments. Switched off until configured.
CREATE TABLE IF NOT EXISTS external_store (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  scheme TEXT NOT NULL CHECK (scheme IN ('http', 'https')),
  host TEXT NOT NULL,
  port INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
  path TEXT NOT NULL CHECK (path LIKE '/%' AND path LIKE '%/'),
  username TEXT NOT NULL,
  password_sealed TEXT NOT NULL,
  network TEXT NOT NULL CHECK (network IN ('public', 'private', 'loopback')),
  address TEXT NOT NULL DEFAULT '',
  cert_sha256 TEXT NOT NULL DEFAULT '',
  folder_id TEXT NOT NULL,
  writer TEXT NOT NULL,
  move_over_bytes INTEGER NOT NULL CHECK (move_over_bytes >= 0),
  cache_bytes INTEGER NOT NULL CHECK (cache_bytes >= 0),
  mode TEXT NOT NULL DEFAULT 'on' CHECK (mode IN ('on', 'paused', 'restored', 'returning')),
  problem TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS remote_files (
  sha256 TEXT PRIMARY KEY CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
  part_bytes INTEGER NOT NULL CHECK (part_bytes > 0),
  parts_done INTEGER NOT NULL DEFAULT 0 CHECK (parts_done >= 0),
  block_hashes BLOB NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('copying', 'checked', 'moved', 'lost')),
  checked_at REAL,
  moved_at REAL,
  read_back_at REAL,
  damaged_at REAL
);
CREATE INDEX IF NOT EXISTS ix_remote_files_state ON remote_files(state);

CREATE TABLE IF NOT EXISTS store_deletes (
  object_name TEXT PRIMARY KEY,
  size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
  queued_at REAL NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0)
);
-- External store v71 end

-- Calendar v76 begin
CREATE TABLE IF NOT EXISTS calendar_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('event','errand','birthday')),
  scope TEXT NOT NULL CHECK (scope IN ('personal','lyra')),
  locked INTEGER NOT NULL CHECK (locked IN (0,1)),
  title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 160 AND trim(title)=title
    AND instr(title,char(0))=0 AND title NOT GLOB ('*[' || char(1) || '-' || char(31) || char(127) || '-' || char(159) || ']*')),
  notes TEXT NOT NULL DEFAULT '' CHECK (length(notes)<=16384),
  day_date TEXT NOT NULL CHECK (date(day_date,'+0 days') IS day_date),
  start_minute INTEGER,
  end_minute INTEGER,
  timezone TEXT NOT NULL CHECK (length(timezone)>0),
  start_at REAL,
  end_at REAL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled')),
  done_at REAL,
  cancelled_at REAL,
  created_by INTEGER NOT NULL REFERENCES principals(id),
  updated_by INTEGER NOT NULL REFERENCES principals(id),
  source_conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  source_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  last_move_by INTEGER REFERENCES principals(id),
  last_move_from_day TEXT,
  last_move_from_start INTEGER,
  last_move_from_end INTEGER,
  last_move_from_timezone TEXT,
  last_move_reason TEXT NOT NULL DEFAULT '' CHECK (length(last_move_reason)<=240),
  last_move_at REAL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version>=1),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  important INTEGER NOT NULL DEFAULT 0 CHECK (important IN (0,1)),
  important_owner_vetoed INTEGER NOT NULL DEFAULT 0 CHECK (important_owner_vetoed IN (0,1)),
  parent_id INTEGER REFERENCES calendar_entries(id) ON DELETE SET NULL,
  parent_review INTEGER NOT NULL DEFAULT 0 CHECK (parent_review IN (0,1)),
  -- Calendar v80 fields
  critical INTEGER NOT NULL DEFAULT 0 CHECK (critical IN (0,1) AND critical <= important),
  location TEXT NOT NULL DEFAULT '' CHECK (length(location)<=512),
  due_minute INTEGER CHECK (due_minute IS NULL OR (kind='errand' AND typeof(due_minute)='integer' AND due_minute BETWEEN 0 AND 1439)),
  last_move_from_due_minute INTEGER CHECK (last_move_from_due_minute IS NULL OR (kind='errand' AND last_move_from_due_minute BETWEEN 0 AND 1439)),
  -- End v80 fields
  CHECK (important + important_owner_vetoed <= 1),
  CHECK (parent_id IS NULL OR (kind='event' AND parent_id<>id)),
  CHECK ((kind='event' AND typeof(start_minute)='integer' AND typeof(end_minute)='integer'
          AND start_minute BETWEEN 0 AND 1439 AND end_minute BETWEEN start_minute+1 AND 1440
          AND typeof(start_at)='real' AND typeof(end_at)='real' AND end_at>start_at)
      OR (kind IN ('errand','birthday') AND start_minute IS NULL AND end_minute IS NULL AND start_at IS NULL AND end_at IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_calendar_day ON calendar_entries(day_date, start_minute, id);
CREATE INDEX IF NOT EXISTS ix_calendar_start ON calendar_entries(start_at, id);
CREATE INDEX IF NOT EXISTS ix_calendar_end ON calendar_entries(end_at);
CREATE INDEX IF NOT EXISTS ix_calendar_open_errands ON calendar_entries(day_date, id)
  WHERE kind='errand' AND status='open';

CREATE INDEX IF NOT EXISTS ix_calendar_parent ON calendar_entries(parent_id, status, start_at);
CREATE TABLE IF NOT EXISTS calendar_entry_attachments (
  entry_id INTEGER NOT NULL REFERENCES calendar_entries(id) ON DELETE CASCADE,
  attachment_id INTEGER NOT NULL REFERENCES attachments(id),
  added_by INTEGER NOT NULL REFERENCES principals(id),
  added_at REAL NOT NULL,
  PRIMARY KEY (entry_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS ix_calendar_attachment ON calendar_entry_attachments(attachment_id);

-- Calendar v76 end
-- Calendar v80 begin
-- Single Owner. Private settings stay out of shared entries and history snapshots.
CREATE TABLE IF NOT EXISTS calendar_reminders (
  entry_id INTEGER PRIMARY KEY REFERENCES calendar_entries(id) ON DELETE CASCADE,
  reminder_minutes INTEGER NOT NULL CHECK (reminder_minutes IN (0,5,10,15,30,60,1440,10080)),
  next_at REAL
);
CREATE INDEX IF NOT EXISTS ix_calendar_reminder_due ON calendar_reminders(next_at) WHERE next_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS calendar_reminder_deliveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_id INTEGER NOT NULL REFERENCES calendar_entries(id) ON DELETE CASCADE,
  fire_at REAL NOT NULL,
  occurrence_at REAL NOT NULL,
  ack_at REAL,
  UNIQUE(entry_id, occurrence_at, fire_at)
);
CREATE INDEX IF NOT EXISTS ix_calendar_reminder_pending ON calendar_reminder_deliveries(fire_at) WHERE ack_at IS NULL;
-- Calendar v80 end
-- Calendar v74 history
CREATE TABLE IF NOT EXISTS calendar_entry_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_id INTEGER NOT NULL REFERENCES calendar_entries(id) ON DELETE CASCADE,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  action TEXT NOT NULL CHECK (action IN ('create','update','move','put_back','complete','reopen','cancel','lock','unlock')),
  reason TEXT NOT NULL DEFAULT '' CHECK (length(reason)<=240),
  before_json TEXT,
  after_json TEXT NOT NULL,
  source_conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  source_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_calendar_history_entry ON calendar_entry_history(entry_id, id DESC);
-- Preserve the audit trail while allowing ON DELETE SET NULL to unlink a
-- deleted source and ON DELETE CASCADE to remove a deleted entry's history.
CREATE TRIGGER IF NOT EXISTS tr_calendar_history_no_update BEFORE UPDATE ON calendar_entry_history
WHEN NEW.id IS NOT OLD.id OR NEW.entry_id IS NOT OLD.entry_id OR NEW.actor_id IS NOT OLD.actor_id
  OR NEW.action IS NOT OLD.action OR NEW.reason IS NOT OLD.reason OR NEW.created_at IS NOT OLD.created_at
  OR NEW.before_json IS NOT OLD.before_json OR NEW.after_json IS NOT OLD.after_json
  OR (NEW.source_conversation_id IS NOT OLD.source_conversation_id
      AND (NEW.source_conversation_id IS NOT NULL OR EXISTS (SELECT 1 FROM conversations WHERE id=OLD.source_conversation_id)))
  OR (NEW.source_message_id IS NOT OLD.source_message_id
      AND (NEW.source_message_id IS NOT NULL OR EXISTS (SELECT 1 FROM messages WHERE id=OLD.source_message_id)))
  OR (NEW.source_task_id IS NOT OLD.source_task_id
      AND (NEW.source_task_id IS NOT NULL OR EXISTS (SELECT 1 FROM tasks WHERE id=OLD.source_task_id)))
BEGIN
  SELECT RAISE(ABORT, 'calendar history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS tr_calendar_history_no_delete BEFORE DELETE ON calendar_entry_history
WHEN EXISTS (SELECT 1 FROM calendar_entries WHERE id=OLD.entry_id)
BEGIN
  SELECT RAISE(ABORT, 'calendar history is append-only');
END;
-- Calendar v74 end

-- Shared drafts v75 begin
CREATE TABLE IF NOT EXISTS screen_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  author_id INTEGER NOT NULL REFERENCES principals(id),
  version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
  text TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('open','used','dismissed','expired')),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_message_id INTEGER UNIQUE REFERENCES messages(id) ON DELETE SET NULL,
  credit TEXT CHECK(credit IN ('drafted_by','drafted_with'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_screen_drafts_open ON screen_drafts(conversation_id) WHERE status='open';
CREATE INDEX IF NOT EXISTS ix_screen_drafts_expiry ON screen_drafts(expires_at) WHERE status='open';

-- Invalid requests can name nonexistent conversations. Store no arguments or text.
CREATE TABLE IF NOT EXISTS screen_draft_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_id INTEGER NOT NULL,
  conversation_id INTEGER,
  proposal_id INTEGER,
  outcome TEXT NOT NULL,
  error_code TEXT,
  created_at REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS screen_draft_audit_update BEFORE UPDATE ON screen_draft_audit
BEGIN SELECT RAISE(ABORT, 'draft audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS screen_draft_audit_delete BEFORE DELETE ON screen_draft_audit
BEGIN SELECT RAISE(ABORT, 'draft audit is append-only'); END;
-- Shared drafts v75 end

-- Screen access v77 begin
-- The absence of an eligibility row means denied. A role round trip needs fresh consent.
CREATE TABLE IF NOT EXISTS screen_access_eligibility (
  principal_id INTEGER PRIMARY KEY REFERENCES principals(id) ON DELETE CASCADE,
  full_access_allowed INTEGER NOT NULL DEFAULT 0 CHECK(full_access_allowed IN (0,1))
);
CREATE TRIGGER IF NOT EXISTS screen_access_role AFTER UPDATE OF role,status,kind ON principals
WHEN NEW.role IS NOT 'senator' OR NEW.kind!='agent' OR NEW.status!='admitted'
BEGIN DELETE FROM screen_access_eligibility WHERE principal_id=NEW.id; END;

-- A public correlation id, never the session handle or a browser/credential token.
CREATE TABLE IF NOT EXISTS screen_access_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_ref TEXT,
  principal_id INTEGER NOT NULL REFERENCES principals(id),
  event_kind TEXT NOT NULL CHECK(event_kind IN ('allow','revoke','start','stop','pause','resume',
    'share','unshare','look','show','point','arrange','find','composer_read','composer_edit','undo','send',
    'ask','decline','handover','attach','detach','interrupt','discover','run','go','draw','clear_mark','clear_all','capture')),
  conversation_id INTEGER REFERENCES conversations(id),
  revision INTEGER,
  outcome TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_screen_access_age ON screen_access_audit(created_at);
CREATE INDEX IF NOT EXISTS ix_screen_access_ref ON screen_access_audit(session_ref,event_kind,conversation_id);
CREATE TRIGGER IF NOT EXISTS screen_access_immutable BEFORE UPDATE ON screen_access_audit
BEGIN SELECT RAISE(ABORT, 'screen access audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS screen_access_prune BEFORE DELETE ON screen_access_audit
WHEN NOT EXISTS(SELECT 1 FROM meta WHERE key='screen_access_prune_before' AND OLD.created_at<=CAST(value AS REAL))
BEGIN SELECT RAISE(ABORT, 'screen access audit is append-only'); END;
-- Screen access v77 end

-- Screen lease v79 begin
-- One controlling window. Only digests of the Owner cookie and tab capability are durable.
CREATE TABLE IF NOT EXISTS screen_leases (
  slot INTEGER PRIMARY KEY CHECK(slot=1),
  agent_id INTEGER NOT NULL REFERENCES principals(id),
  credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
  auth_hash TEXT NOT NULL REFERENCES web_sessions(id_hash) ON DELETE CASCADE,
  tab_id TEXT NOT NULL,
  binding_hash TEXT NOT NULL,
  session_ref TEXT NOT NULL UNIQUE,
  grant_epoch INTEGER NOT NULL CHECK(grant_epoch>0),
  granted_at REAL NOT NULL,
  expires_at REAL NOT NULL CHECK(expires_at>granted_at AND expires_at<=granted_at+7200),
  last_owner_activity_at REAL NOT NULL,
  paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1))
);
-- Screen lease v79 end

-- Widget public shares v78 begin
CREATE TABLE IF NOT EXISTS widget_shares (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT NOT NULL UNIQUE,
  widget_message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,
  bundle_sha256 TEXT NOT NULL REFERENCES widget_bundles(sha256),
  public_json TEXT NOT NULL,
  title_snapshot TEXT NOT NULL,
  height_hint INTEGER,
  passcode_hash TEXT NOT NULL,
  passcode_salt TEXT NOT NULL,
  code_version INTEGER NOT NULL DEFAULT 1 CHECK (code_version >= 1),
  expires_at REAL,
  revoked_at REAL,
  created_by INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  snapshot_updated_at REAL NOT NULL,
  view_count INTEGER NOT NULL DEFAULT 0 CHECK (view_count >= 0),
  last_accessed_at REAL,
  snapshot_media_lost INTEGER NOT NULL DEFAULT 0 CHECK (snapshot_media_lost IN (0, 1))
);
CREATE INDEX IF NOT EXISTS ix_widget_shares_widget ON widget_shares(widget_message_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_widget_shares_bundle ON widget_shares(bundle_sha256);
CREATE INDEX IF NOT EXISTS ix_widget_shares_active ON widget_shares(revoked_at, expires_at);

CREATE TABLE IF NOT EXISTS widget_share_media (
  share_id INTEGER NOT NULL REFERENCES widget_shares(id) ON DELETE CASCADE,
  media_key TEXT NOT NULL,
  attachment_id INTEGER NOT NULL REFERENCES attachments(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
  position INTEGER NOT NULL CHECK (position >= 0),
  PRIMARY KEY (share_id, media_key),
  UNIQUE (share_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS ix_widget_share_media_order ON widget_share_media(share_id, position, media_key);
CREATE INDEX IF NOT EXISTS ix_widget_share_media_att ON widget_share_media(attachment_id, share_id);
CREATE TRIGGER IF NOT EXISTS tr_widget_share_media_attachment_delete
BEFORE DELETE ON attachments
BEGIN
  UPDATE widget_shares
  SET snapshot_media_lost = 1
  WHERE id IN (SELECT share_id FROM widget_share_media WHERE attachment_id = OLD.id);
END;
-- Widget public shares v78 end
