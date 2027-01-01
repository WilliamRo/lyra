# =============================================================================
# db.py: SQLite (WAL): one write connection behind a process lock, a small pool of read-only
# connections for reads (Task #329), and migrations.
# =============================================================================

from contextlib import contextmanager
from importlib import resources
import json
import logging
import re
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time


log = logging.getLogger(__name__)
SCHEMA_VERSION = 80
READ_POOL_MAX = 8          # read-only WAL connections; past this, reads share the write connection
WAL_JOURNAL_SIZE_LIMIT = 16 * 1024 * 1024      # 16 MiB: cap retained -wal file size after checkpoints
INCREMENTAL_VACUUM_THRESHOLD_PAGES = 256       # ~1 MiB at 4 KiB pages before incremental page reclamation
INCREMENTAL_VACUUM_STEP_PAGES = 256            # bounded pages reclaimed per periodic maintenance pass
SQLITE_MAINTENANCE_INTERVAL_SEC = 900.0        # 15 min throttle for page/WAL/planner maintenance
POOLS_ACCOUNT_KEY_INDEX_SQL = (
  'CREATE UNIQUE INDEX IF NOT EXISTS uq_pools_provider_account_key '
  'ON pools(provider, account_key) WHERE account_key IS NOT NULL'
)
DELIVERY_ATTEMPTS_MSG_INDEX_SQL = (
  'CREATE INDEX IF NOT EXISTS ix_delivery_attempts_msg '
  'ON delivery_attempts(message_id, recipient_id, id)'
)
MESSAGES_COMMENT_INDEXES_SQL = (
  'CREATE INDEX IF NOT EXISTS ix_messages_comment_thread '
  'ON messages(comment_thread_id, id) WHERE comment_thread_id IS NOT NULL; '
  'CREATE INDEX IF NOT EXISTS ix_messages_conv_main '
  'ON messages(conversation_id, id) WHERE comment_thread_id IS NULL; '
  'CREATE INDEX IF NOT EXISTS ix_messages_conv_comments '
  'ON messages(conversation_id, id) WHERE comment_thread_id IS NOT NULL;'
)
MESSAGES_WIDGET_INDEX_SQL = (
  'CREATE INDEX IF NOT EXISTS ix_messages_conv_widget '
  "ON messages(conversation_id, id DESC) WHERE message_kind = 'widget';"
)
PINNED_MESSAGES_V27_STMTS = (
  """CREATE TABLE IF NOT EXISTS pinned_messages (
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    pinned_by INTEGER NOT NULL REFERENCES principals(id),
    pinned_at REAL NOT NULL,
    PRIMARY KEY (conversation_id, message_id)
  )""",
  'CREATE INDEX IF NOT EXISTS ix_pinned_messages_conv ON pinned_messages(conversation_id, pinned_at DESC, message_id DESC)',
  'CREATE INDEX IF NOT EXISTS ix_pinned_messages_msg ON pinned_messages(message_id)',
  """CREATE TRIGGER IF NOT EXISTS tr_pinned_messages_msg_delete
    AFTER DELETE ON messages
    BEGIN
      DELETE FROM pinned_messages WHERE message_id = OLD.id;
    END""",
  """CREATE TRIGGER IF NOT EXISTS tr_pinned_messages_msg_cancelled
    AFTER UPDATE OF state ON messages
    WHEN NEW.state = 'cancelled'
    BEGIN
      DELETE FROM pinned_messages WHERE message_id = NEW.id;
    END""",
  """CREATE TRIGGER IF NOT EXISTS tr_pinned_messages_msg_redact
    AFTER UPDATE OF body ON messages
    WHEN TRIM(NEW.body) = ''
     AND NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.message_id = NEW.id)
    BEGIN
      DELETE FROM pinned_messages WHERE message_id = NEW.id;
    END""",
)
OAUTH_MCP_V29_STMTS = (
  """CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_name TEXT NOT NULL,
    redirect_uris TEXT NOT NULL,
    grant_types TEXT NOT NULL,
    response_types TEXT NOT NULL,
    token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
    created_at REAL NOT NULL,
    consented_at REAL
  )""",
  'CREATE INDEX IF NOT EXISTS ix_oauth_clients_unconsented ON oauth_clients(consented_at, created_at)',
  """CREATE TABLE IF NOT EXISTS oauth_pending_authorizations (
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
  )""",
  'CREATE INDEX IF NOT EXISTS ix_oauth_pending_expires ON oauth_pending_authorizations(expires_at, used_at)',
  """CREATE TABLE IF NOT EXISTS oauth_auth_codes (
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
  )""",
  'CREATE INDEX IF NOT EXISTS ix_oauth_codes_principal ON oauth_auth_codes(principal_id, expires_at)',
  """CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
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
  )""",
  'CREATE INDEX IF NOT EXISTS ix_oauth_refresh_principal ON oauth_refresh_tokens(principal_id, revoked_at)',
  'CREATE INDEX IF NOT EXISTS ix_oauth_refresh_family ON oauth_refresh_tokens(family_id, revoked_at)',
)
TASK215_V30_STMTS = (
  """CREATE TABLE IF NOT EXISTS agent_steer (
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
  )""",
  'CREATE INDEX IF NOT EXISTS ix_agent_steer_principal_status ON agent_steer(principal_id, status, priority DESC, requested_at, id)',
  "CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_steer_open_sender_target ON agent_steer(sender_id, principal_id) WHERE status IN ('queued', 'interrupting', 'fallback_queued', 'running')",
  """CREATE TABLE IF NOT EXISTS owner_work_detail (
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
  )""",
)
OWNER_PREFS_V31_STMTS = (
  """CREATE TABLE IF NOT EXISTS owner_prefs (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
  )""",
)


TASK242_V33_TABLE = """CREATE TABLE IF NOT EXISTS mcp_read_all_audit (
  principal_id INTEGER NOT NULL,
  conversation_id INTEGER NOT NULL,
  hour REAL NOT NULL,
  tool TEXT NOT NULL,
  reads INTEGER NOT NULL DEFAULT 0,
  first_at REAL NOT NULL,
  last_at REAL NOT NULL,
  PRIMARY KEY (principal_id, conversation_id, hour, tool)
)"""


def _seed_hooks_sql():
  defaults = ('valid_question_card', 'awaiting_owner_requires_card', 'no_chat_secrets',
              'no_local_paths', 'no_private_ips')
  now = "CAST(strftime('%s','now') AS REAL)"
  return ''.join(
    "INSERT INTO policy_hooks(scope,name,kind,action,created_at,updated_at) "
    f"SELECT 'org','{kind}','{kind}','warn',{now},{now} "
    f"WHERE NOT EXISTS(SELECT 1 FROM policy_hooks WHERE scope='org' AND name='{kind}');"
    for kind in defaults
  ) + ("INSERT OR IGNORE INTO policy_hook_audit(rule_id,version,operation,updated_at,definition) "
       "SELECT id,version,'seed',updated_at,'{\"scope\":\"org\",\"action\":\"warn\",\"kind\":\"' || kind || '\"}' "
       "FROM policy_hooks WHERE updated_by IS NULL;")


HANDOFF_RULE_NAME = 'Hand the baton on'


def _seed_handoff_rule_sql():
  """Task #260: the org rule for unmentioned stage verdicts, seeded in warn mode and only for task chats."""
  now = "CAST(strftime('%s','now') AS REAL)"
  return (
    "INSERT INTO policy_hooks(scope,name,kind,action,chat_kinds,created_at,updated_at) "
    f"SELECT 'org','{HANDOFF_RULE_NAME}','handoff_requires_mention','warn','[\"task\"]',{now},{now} "
    "WHERE NOT EXISTS(SELECT 1 FROM policy_hooks WHERE scope='org' AND name='" + HANDOFF_RULE_NAME + "');"
    "INSERT OR IGNORE INTO policy_hook_audit(rule_id,version,operation,updated_at,definition) "
    "SELECT id,version,'seed',updated_at,'{\"scope\":\"org\",\"action\":\"warn\",\"kind\":\"handoff_requires_mention\"}' "
    "FROM policy_hooks WHERE kind='handoff_requires_mention' AND updated_by IS NULL;"
  )


def seed_system_principal(conn, now):
  """The built-in 'Lyra watchdog' principal (kind 'system'): it can post but never sign in and appears in no list."""
  if conn.execute("SELECT 1 FROM principals WHERE kind='system'").fetchone():
    return
  conn.execute("INSERT INTO principals(kind, handle, display_name, status, created_at, admitted_at) "
               "VALUES ('system', 'lyra', 'Lyra watchdog', 'admitted', ?, ?)", (now, now))


def _schema_sql():
  return resources.files('lyra_server').joinpath('schema.sql').read_text('utf-8')


class _ThreadLock:
  """db.lock: a re-entrant lock that knows whether the calling thread holds it (Task #329)."""

  def __init__(self, tls):
    self._lock = threading.RLock()
    self._tls = tls

  def acquire(self, blocking=True, timeout=-1):
    if not self._lock.acquire(blocking, timeout):
      return False
    self._tls.locks = getattr(self._tls, 'locks', 0) + 1
    return True

  def release(self):
    self._tls.locks -= 1
    self._lock.release()

  __enter__ = acquire

  def __exit__(self, *exc):
    self.release()

  def held(self):
    return getattr(self._tls, 'locks', 0) > 0

  _is_owned = held                    # the RLock spelling, for callers (and tests) that use it


class Database:
  """Writes serialize through one connection under db.lock; reads use read-only WAL connections.

  Task #329: with self.db.read() as c gives one consistent snapshot on a pooled read-only connection without
  db.lock, so a long board read no longer stalls writers, heartbeats or SSE. Rules, per thread:
    - inside tx(), or while holding db.lock, reads (read(), one(), all(), conn) use the write connection, so the
      thread sees its own uncommitted writes;
    - inside read(), nested read(), one(), all() and conn reuse that connection and snapshot;
    - tx() inside read() raises RuntimeError;
    - one() and all() elsewhere take a pooled connection for the one statement.
  Never hold read() across events.wait(), sleeps or network writes: an open snapshot pins the WAL.
  An in-memory database has one connection, so every read takes db.lock as before.
  """

  def __init__(self, path, *, clock=time.time, shell_days=90):
    self.path = Path(path)
    self._file_backed = str(path) != ':memory:'
    if self._file_backed:
      self.path.parent.mkdir(parents=True, exist_ok=True)
      try:
        os.chmod(self.path.parent, 0o700)
      except OSError:
        pass
    self._tls = threading.local()
    self.lock = _ThreadLock(self._tls)
    self._pool_lock = threading.Lock()
    self._pool_cv = threading.Condition(self._pool_lock)
    self._read_idle = []
    self._read_all = []
    self._leased = 0                  # read connections out right now; close() waits for them
    self._closed = False
    self._trace = None
    self._ro_uri = self.path.resolve().as_uri() + '?mode=ro' if self._file_backed else None
    self.cache_token = secrets.token_hex(8)
    self._write_conn = self._open_writer()
    try:
      os.chmod(self.path, 0o600)
    except OSError:
      pass
    try:
      self._migrate(clock, shell_days)
    except BaseException:
      self._write_conn.close()
      raise

  def _open_writer(self):
    c = sqlite3.connect(
      str(self.path) if self._file_backed else ':memory:', check_same_thread=False, isolation_level=None, timeout=30,
    )
    c.row_factory = sqlite3.Row
    # Enable INCREMENTAL auto_vacuum on brand-new databases before journal_mode=WAL writes page 1.
    # Existing auto_vacuum=NONE databases are left unchanged until an explicit offline VACUUM.
    if c.execute('PRAGMA page_count').fetchone()[0] == 0:
      c.execute('PRAGMA auto_vacuum=INCREMENTAL')
    c.execute('PRAGMA journal_mode=WAL')
    c.execute(f'PRAGMA journal_size_limit={WAL_JOURNAL_SIZE_LIMIT}')
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA synchronous=NORMAL')
    c.execute('PRAGMA busy_timeout=5000')
    # Sorts and temporary B-trees (an index build on a large table, a big read) stay in memory: under systemd
    # ProtectSystem=strict the temp directories and the working directory are read-only.
    c.execute('PRAGMA temp_store=MEMORY')
    if self._trace is not None:
      c.set_trace_callback(self._trace)
    return c

  def maintain_sqlite(self, *, freelist_threshold=INCREMENTAL_VACUUM_THRESHOLD_PAGES,
                      vacuum_pages=INCREMENTAL_VACUUM_STEP_PAGES):
    """Bounded, non-blocking SQLite maintenance: incremental vacuum, PASSIVE WAL checkpoint, PRAGMA optimize.

    Never runs full VACUUM and uses a scoped busy_timeout=0 so external writer contention returns
    immediately instead of holding db.lock for seconds.
    """
    result = {
      'auto_vacuum': 0,
      'freelist_before': 0,
      'pages_reclaimed': 0,
      'wal_checkpoint': None,
      'optimized': False,
      'busy': False,
    }
    with self.lock:
      c = self._write_conn
      if c.in_transaction:
        return result
      prev_timeout = int(c.execute('PRAGMA busy_timeout').fetchone()[0])
      c.execute('PRAGMA busy_timeout=0')
      try:
        auto_vacuum = int(c.execute('PRAGMA auto_vacuum').fetchone()[0])
        freelist = int(c.execute('PRAGMA freelist_count').fetchone()[0])
        result['auto_vacuum'] = auto_vacuum
        result['freelist_before'] = freelist
        if auto_vacuum == 2 and freelist > int(freelist_threshold) and int(vacuum_pages) > 0:
          # Use executescript() (sqlite3_exec) instead of execute().fetchall(): SQLite's PRAGMA
          # incremental_vacuum(N) yields SQLITE_ROW per page with column_count == 0, so Python 3.11+
          # execute().fetchall() stops after 1 page.
          c.executescript(f'PRAGMA incremental_vacuum({int(vacuum_pages)});')
          freelist_after = int(c.execute('PRAGMA freelist_count').fetchone()[0])
          result['pages_reclaimed'] = max(0, freelist - freelist_after)
        if self._file_backed:
          cp = c.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
          result['wal_checkpoint'] = tuple(cp) if cp is not None else None
        c.execute('PRAGMA optimize').fetchall()
        result['optimized'] = True
      except sqlite3.OperationalError as exc:
        if c.in_transaction:
          self._end_failed_tx()
        msg = str(exc).lower()
        if 'locked' in msg or 'busy' in msg:
          result['busy'] = True
        else:
          raise
      finally:
        try:
          if not self._write_conn.in_transaction:
            self._write_conn.execute(f'PRAGMA busy_timeout={prev_timeout}')
        except sqlite3.Error:
          pass
    return result

  def _end_failed_tx(self):
    """After a failed write, under db.lock: roll back (once more if that fails), and if the connection is still
    inside the transaction, close it so SQLite discards the uncommitted rows, then open a clean one.

    SQLite may already have rolled back by itself (a disk I/O error, a full disk); nothing here raises, so the
    caller's own error is the one that propagates.
    """
    c = self._write_conn
    for _ in range(2):
      if not c.in_transaction:
        return
      try:
        c.execute('ROLLBACK')
      except sqlite3.Error:
        pass
    if not c.in_transaction:
      return
    log.error('ROLLBACK failed twice; replacing the write connection to discard the open transaction')
    try:
      c.close()
    except sqlite3.Error:
      pass
    if not self._file_backed:
      return                          # an in-memory database ends with its only connection
    try:
      self._write_conn = self._open_writer()
    except sqlite3.Error:
      log.exception('could not reopen the write connection; writes will fail until restart')

  @property
  def conn(self):
    """The connection this thread should use: its read() connection inside read(), else the write connection."""
    reads = getattr(self._tls, 'reads', None)
    return reads[-1] if reads else self._write_conn

  # --- schema --------------------------------------------------------------

  def _version(self):
    try:
      row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
      return int(row[0]) if row else 0
    except sqlite3.OperationalError:
      return 0

  def _migrate(self, clock=time.time, shell_days=90):
    with self.lock:
      v = self._version()
      if v == 0:
        self.conn.executescript(
          'BEGIN;' + _schema_sql() + POOLS_ACCOUNT_KEY_INDEX_SQL + ';' +
          DELIVERY_ATTEMPTS_MSG_INDEX_SQL + ';' +
          MESSAGES_COMMENT_INDEXES_SQL + MESSAGES_WIDGET_INDEX_SQL + _seed_hooks_sql() + _seed_handoff_rule_sql() +
          f"PRAGMA user_version={SCHEMA_VERSION}; INSERT INTO meta VALUES ('schema_version', '{SCHEMA_VERSION}'); COMMIT;"
        )
        with self.tx() as c:
          # The Lyra system principal is not created here: on a fresh database it would take id 1, which belongs
          # to the Owner. The watchdog creates it the first time it has a nudge to post (an upgraded database
          # gets it in the v36 migration).
          c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('account_secret', ?)",
                    (secrets.token_hex(32),))
          c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('widget_share_secret', ?)",
                    (secrets.token_hex(32),))
          c.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('charter_migrated', ?)",
            (dumps({'imported_count': 0, 'tiers': {}}),),
          )
          c.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('memory_layers_consolidated', ?)",
            (dumps({'moved_member_to_org': 0, 'moved_consul_to_senator': 0, 'archived_owner': 0, 'deduped': 0}),),
          )
        return
      if v == 1:
        self.conn.executescript(
          'BEGIN;'
          'ALTER TABLE principals ADD COLUMN role TEXT;'
          "CREATE UNIQUE INDEX IF NOT EXISTS uq_principal_consul ON principals(role) "
          "WHERE role = 'consul';"
          'ALTER TABLE invites ADD COLUMN issued_by_principal_id INTEGER;'
          'ALTER TABLE invites ADD COLUMN reason TEXT;'
          "UPDATE meta SET value='2' WHERE key='schema_version'; COMMIT;"
        )
        v = 2
      if v in (2, 3):
        # Apply all remaining DDL atomically, including the v3 tables for a v2 input.
        add_capabilities = 'ALTER TABLE presence ADD COLUMN capabilities TEXT;' if v == 2 else ''
        self.conn.executescript(
          'BEGIN;' + add_capabilities +
          'ALTER TABLE principals ADD COLUMN avatar TEXT;'
          'ALTER TABLE pools ADD COLUMN account_label TEXT;'
          'ALTER TABLE pools ADD COLUMN subscription TEXT;'
          'ALTER TABLE pools ADD COLUMN notes TEXT;'
          'ALTER TABLE presence ADD COLUMN host_metrics TEXT;'
          'ALTER TABLE conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0;'
          'ALTER TABLE conversations ADD COLUMN pinned_at REAL;' + _schema_sql() +
          "UPDATE meta SET value='4' WHERE key='schema_version'; COMMIT;"
        )
        v = 4
      if v == 4:
        v5_cols = (
          ('principals', 'hold_reason', 'TEXT'),
          ('principals', 'hold_since', 'REAL'),
          ('presence', 'activity_state', 'TEXT'),
          ('presence', 'activity_since', 'REAL'),
          ('presence', 'last_activity_at', 'REAL'),
          ('presence', 'turn_started_at', 'REAL'),
          ('presence', 'derived_status', 'TEXT'),
          ('messages', 'client_sent_at', 'REAL'),
          ('messages', 'cancelled_at', 'REAL'),
          ('tasks', 'version', 'INTEGER NOT NULL DEFAULT 1'),
          ('tasks', 'status_changed_at', 'REAL'),
          ('tasks', 'started_at', 'REAL'),
          ('tasks', 'completed_at', 'REAL'),
          ('tasks', 'blocked_reason', 'TEXT'),
        )
        stmts = []
        cols_by_table = {}
        for tbl, col, ddl in v5_cols:
          if tbl not in cols_by_table:
            cols_by_table[tbl] = {r[1] for r in self.conn.execute(f'PRAGMA table_info({tbl})')}
          if col not in cols_by_table[tbl]:
            stmts.append(f'ALTER TABLE {tbl} ADD COLUMN {col} {ddl};')
        self.conn.executescript(
          'BEGIN;' + ''.join(stmts) + _schema_sql() +
          "UPDATE meta SET value='5' WHERE key='schema_version'; COMMIT;"
        )
        v = 5
      if v == 5:
        v6_cols = (
          ('tasks', 'leader_principal_id', 'INTEGER REFERENCES principals(id)'),
          ('conversations', 'project_id', 'INTEGER REFERENCES projects(id)'),
          ('conversations', 'task_id', 'INTEGER REFERENCES tasks(id)'),
          ('messages', 'mentions', 'TEXT'),
          ('delivery_attempts', 'recipient_id', 'INTEGER'),
          ('delivery_attempts', 'delivery_id', 'INTEGER'),
        )
        stmts = []
        cols_by_table = {}
        for tbl, col, ddl in v6_cols:
          if tbl not in cols_by_table:
            cols_by_table[tbl] = {r[1] for r in self.conn.execute(f'PRAGMA table_info({tbl})')}
          if col not in cols_by_table[tbl]:
            stmts.append(f'ALTER TABLE {tbl} ADD COLUMN {col} {ddl};')
        self.conn.executescript(
          'BEGIN;' + ''.join(stmts) + _schema_sql() +
          "UPDATE tasks SET leader_principal_id = COALESCE(leader_principal_id, "
          "(SELECT principal_id FROM task_assignees WHERE task_id=tasks.id ORDER BY assigned_at, principal_id LIMIT 1));"
          "INSERT OR IGNORE INTO conversations(kind, dm_pair_key, project_id, created_at) "
          "SELECT 'project', 'project:' || id, id, created_at FROM projects;"
          "INSERT OR IGNORE INTO conversations(kind, dm_pair_key, project_id, task_id, created_at) "
          "SELECT 'task', 'task:' || id, project_id, id, created_at FROM tasks;"
          "INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) "
          "SELECT cv.id, pm.principal_id FROM conversations cv "
          "JOIN project_members pm ON pm.project_id = cv.project_id WHERE cv.kind='project';"
          "INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) "
          "SELECT cv.id, p.id FROM conversations cv CROSS JOIN principals p "
          "WHERE cv.kind IN ('project', 'task') AND p.kind='owner' AND p.status='admitted';"
          "INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) "
          "SELECT cv.id, ta.principal_id FROM conversations cv "
          "JOIN task_assignees ta ON ta.task_id = cv.task_id WHERE cv.kind='task';"
          "INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) "
          "SELECT cv.id, p.pm_principal_id FROM conversations cv "
          "JOIN projects p ON p.id = cv.project_id WHERE cv.kind='task' AND p.pm_principal_id IS NOT NULL;"
          "UPDATE meta SET value='6' WHERE key='schema_version'; COMMIT;"
        )
        v = 6
      if v == 6:
        # v7 (Stage 5F) is additive: the task_history table and its index (CREATE ... IF NOT EXISTS in schema.sql).
        self.conn.executescript(
          'BEGIN;' + _schema_sql() + "UPDATE meta SET value='7' WHERE key='schema_version'; COMMIT;"
        )
        v = 7
      if v == 7:
        # v8 (Stage 5D): agent-reported model catalogs and the owner's desired model/effort per agent.
        # A v7 database is either production Stage 5F (task_history, no model tables) or a pre-release
        # Stage 5D build (model tables, no task_history): the column check and _schema_sql() (CREATE
        # ... IF NOT EXISTS) bring either one to v8.
        presence_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(presence)')}
        add_catalog = '' if 'model_catalog' in presence_cols else 'ALTER TABLE presence ADD COLUMN model_catalog TEXT;'
        self.conn.executescript(
          'BEGIN;' + add_catalog + _schema_sql() +
          "UPDATE meta SET value='8' WHERE key='schema_version'; COMMIT;"
        )
        v = 8
      if v == 8:
        # Pre-release Stage 5D databases may lack the confirmed model columns, or have them unfilled:
        # applied rows carry their confirmed model/effort in applied_*.
        cols = {r[1] for r in self.conn.execute('PRAGMA table_info(agent_model_config)')}
        missing = [c for c in ('confirmed_model', 'confirmed_effort') if c not in cols]
        self.conn.executescript('BEGIN;' + ''.join(
          f'ALTER TABLE agent_model_config ADD COLUMN {c} TEXT;' for c in missing) +
          "UPDATE agent_model_config SET confirmed_model=COALESCE(confirmed_model, applied_model), "
          "confirmed_effort=COALESCE(confirmed_effort, applied_effort) WHERE status='applied' "
          "AND (confirmed_model IS NULL OR confirmed_effort IS NULL) "
          "AND (applied_model IS NOT NULL OR applied_effort IS NOT NULL);"
          'COMMIT;')
      if v == 8:
        # v9 (Task #21), additive: who did the work on a timeline row (task_history.worker_ids, NULL for
        # older rows: the poster), a row's handoff (task_history.handoff) and who is working on a task right
        # now (tasks.active_worker_principal_id).
        th_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(task_history)')}
        t_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(tasks)')}
        adds = ('' if 'worker_ids' in th_cols else 'ALTER TABLE task_history ADD COLUMN worker_ids TEXT;') + (
          '' if 'handoff' in th_cols else 'ALTER TABLE task_history ADD COLUMN handoff TEXT;') + (
          '' if 'active_worker_principal_id' in t_cols
          else 'ALTER TABLE tasks ADD COLUMN active_worker_principal_id INTEGER REFERENCES principals(id);')
        self.conn.executescript(
          'BEGIN;' + adds + _schema_sql() + "UPDATE meta SET value='9' WHERE key='schema_version'; COMMIT;"
        )
        v = 9
      if v == 9:
        # v10 (Task #24), additive: a project's avatar (projects.avatar, JSON in the principals.avatar format;
        # NULL means initials and a stable color). A database first created at v2 to v9 already has the column
        # when schema.sql created its projects table; the column check covers both.
        p_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(projects)')}
        add_avatar = '' if 'avatar' in p_cols else 'ALTER TABLE projects ADD COLUMN avatar TEXT;'
        self.conn.executescript(
          'BEGIN;' + add_avatar + _schema_sql() + "UPDATE meta SET value='10' WHERE key='schema_version'; COMMIT;"
        )
        v = 10
      if v == 10:
        # v11 (Task #15, Stage 5H), additive: the role_policies table (info and charter per role tier) and its
        # four empty seed rows, both from schema.sql (CREATE ... IF NOT EXISTS, INSERT OR IGNORE). Roles are kept.
        self.conn.executescript(
          'BEGIN;' + _schema_sql() + "UPDATE meta SET value='11' WHERE key='schema_version'; COMMIT;"
        )
        v = 11
      if v == 11:
        # v12 (Task #36, Co-Consuls): up to two Consuls. The single-holder index goes (the cap of two is enforced
        # in the appointing transaction); consul_since orders the holders, backfilled for a sitting Consul.
        # An older chain may already have rebuilt principals from the current schema, column included.
        cols = {r[1] for r in self.conn.execute('PRAGMA table_info(principals)')}
        add = '' if 'consul_since' in cols else 'ALTER TABLE principals ADD COLUMN consul_since REAL;'
        self.conn.executescript(
          'BEGIN;'
          'DROP INDEX IF EXISTS uq_principal_consul;' + add +
          "UPDATE principals SET consul_since=COALESCE(admitted_at, created_at) "
          "WHERE role='consul' AND consul_since IS NULL;"
          "UPDATE meta SET value='12' WHERE key='schema_version'; COMMIT;")
        v = 12
      if v == 12:
        # Role badge overrides are additive. No row means use the original theme colors and glyph.
        self.conn.executescript(
          'BEGIN;' + _schema_sql() + "UPDATE meta SET value='13' WHERE key='schema_version'; COMMIT;")
        v = 13
      if v == 13:
        self.conn.executescript(
          'BEGIN;' + _schema_sql() + "UPDATE meta SET value='14' WHERE key='schema_version'; COMMIT;")
        v = 14
      # The first v14 development milestone predated chat-bound staged images.
      if v == 14 and not self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='guest_upload_chats'").fetchone():
        self.conn.executescript('BEGIN;' + _schema_sql() + 'COMMIT;')
      if v == 14:
        self.conn.executescript("""BEGIN;
CREATE TABLE IF NOT EXISTS favorites (
  principal_id INTEGER NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
  item_type TEXT NOT NULL CHECK (item_type IN ('project','task','message')),
  item_id INTEGER NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (principal_id,item_type,item_id)
);
CREATE INDEX IF NOT EXISTS ix_favorites_recent ON favorites(principal_id,created_at DESC);
UPDATE meta SET value='15' WHERE key='schema_version';
COMMIT;""")
        v = 15
      if v == 15:
        # The unified guest board uses the existing grants and favorites tables.
        with self.conn:
          self.conn.execute("UPDATE meta SET value='16' WHERE key='schema_version'")
        v = 16
      if v == 16:
        # v17 (Task #72) is additive: the memories table and its index (CREATE ... IF NOT EXISTS in schema.sql).
        self.conn.executescript(
          'BEGIN;' + _schema_sql() + "UPDATE meta SET value='17' WHERE key='schema_version'; COMMIT;")
        v = 17
      if v == 17:
        # Earlier upgrade paths also use the current schema.sql to create missing tables.
        columns = {r['name'] for r in self.conn.execute('PRAGMA table_info(memories)')}
        add_editor = '' if 'updated_by_id' in columns else (
          'ALTER TABLE memories ADD COLUMN updated_by_id INTEGER REFERENCES principals(id);')
        self.conn.executescript('BEGIN IMMEDIATE;' + add_editor + _schema_sql() + """
          UPDATE memories SET updated_by_id=author_id WHERE updated_by_id IS NULL;
          INSERT OR REPLACE INTO memory_notebooks(notebook_id,revision)
            SELECT DISTINCT COALESCE(scope_id,0),1 FROM memories WHERE status='active';
          UPDATE meta SET value='18' WHERE key='schema_version';
          COMMIT;""")
        v = 18
      if v == 18:
        self.conn.executescript('BEGIN IMMEDIATE;' + _schema_sql() +
                                "UPDATE meta SET value='19' WHERE key='schema_version'; COMMIT;")
        v = 19
      if v == 19:
        with self.tx() as c:
          pool_cols = {r[1] for r in c.execute('PRAGMA table_info(pools)')}
          p_cols = {r[1] for r in c.execute('PRAGMA table_info(principals)')}
          ak_col = 'account_key' if 'account_key' in pool_cols else 'NULL'
          cb_col = 'created_by' if 'created_by' in pool_cols else 'NULL'
          c.execute("""CREATE TABLE pools_v20 (
            id INTEGER PRIMARY KEY,
            provider TEXT NOT NULL,
            label TEXT NOT NULL,
            account_label TEXT,
            subscription TEXT,
            notes TEXT,
            reporter_principal_id INTEGER,
            usage TEXT,
            reported_at REAL,
            created_at REAL NOT NULL,
            account_key TEXT,
            created_by INTEGER
          )""")
          c.execute(
            'INSERT INTO pools_v20(id, provider, label, account_label, subscription, notes, '
            'reporter_principal_id, usage, reported_at, created_at, account_key, created_by) '
            'SELECT id, provider, label, account_label, subscription, notes, '
            f'reporter_principal_id, usage, reported_at, created_at, {ak_col}, {cb_col} FROM pools'
          )
          c.execute('DROP TABLE pools')
          c.execute('ALTER TABLE pools_v20 RENAME TO pools')
          c.execute(POOLS_ACCOUNT_KEY_INDEX_SQL)
          if 'pool_since' not in p_cols:
            c.execute('ALTER TABLE principals ADD COLUMN pool_since REAL')
          if 'pool_account_key' not in p_cols:
            c.execute('ALTER TABLE principals ADD COLUMN pool_account_key TEXT')
          c.execute(
            'UPDATE principals SET pool_since = COALESCE(admitted_at, created_at) '
            'WHERE pool_id IS NOT NULL AND pool_since IS NULL'
          )
          for pool in c.execute('SELECT id, reporter_principal_id FROM pools').fetchall():
            cur_rep = pool['reporter_principal_id']
            eligible = cur_rep is not None and c.execute(
              "SELECT 1 FROM principals WHERE id=? AND pool_id=? AND kind='agent' "
              "AND status='admitted' AND hold_since IS NULL",
              (cur_rep, pool['id']),
            ).fetchone() is not None
            if not eligible:
              nxt = c.execute(
                "SELECT id FROM principals WHERE pool_id=? AND kind='agent' "
                "AND status='admitted' AND hold_since IS NULL "
                'ORDER BY COALESCE(pool_since, admitted_at, created_at, 0), id LIMIT 1',
                (pool['id'],),
              ).fetchone()
              new_rep = nxt['id'] if nxt else None
              if new_rep != cur_rep:
                c.execute(
                  'UPDATE pools SET reporter_principal_id=?, usage=NULL, reported_at=NULL WHERE id=?',
                  (new_rep, pool['id']),
                )
          c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('account_secret', ?)",
                    (secrets.token_hex(32),))
          c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('widget_share_secret', ?)",
                    (secrets.token_hex(32),))
          c.execute("UPDATE meta SET value='20' WHERE key='schema_version'")
        v = 20
      if v == 20:
        self.conn.executescript('BEGIN IMMEDIATE;' + _schema_sql() +
                                "UPDATE meta SET value='21' WHERE key='schema_version'; COMMIT;")
        v = 21
      if v == 21:
        with self.tx() as c:
          pool_cols = {r[1] for r in c.execute('PRAGMA table_info(pools)')}
          if 'name' not in pool_cols:
            c.execute('ALTER TABLE pools ADD COLUMN name TEXT')
          c.execute("UPDATE meta SET value='22' WHERE key='schema_version'")
        v = 22
      if v == 22:
        with self.tx() as c:
          c.execute(
            'CREATE TABLE IF NOT EXISTS message_mentions ('
            'message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE, '
            'principal_id INTEGER NOT NULL REFERENCES principals(id), '
            'PRIMARY KEY (message_id, principal_id))'
          )
          c.execute('CREATE INDEX IF NOT EXISTS ix_message_mentions_principal ON message_mentions(principal_id, message_id)')
          c.execute('CREATE INDEX IF NOT EXISTS ix_guest_projects_project ON guest_projects(project_id, invite_id)')
          c.execute('CREATE INDEX IF NOT EXISTS ix_guest_tasks_task ON guest_tasks(task_id, invite_id)')
          owner = c.execute(
            "SELECT id, LOWER(COALESCE(handle, 'owner')) AS handle FROM principals WHERE kind='owner' LIMIT 1"
          ).fetchone()
          guest_rows = c.execute(
            'SELECT gi.id AS invite_id, gi.guest_id, LOWER(p.handle) AS handle '
            'FROM guest_invites gi '
            "JOIN users u ON u.principal_id=gi.guest_id AND u.role='guest' AND u.status='active' "
            "JOIN principals p ON p.id=gi.guest_id AND p.kind='guest' AND p.status='admitted' "
            'WHERE gi.guest_id IS NOT NULL AND p.handle IS NOT NULL'
          ).fetchall()
          guest_handles = {r['guest_id']: r['handle'] for r in guest_rows}
          invite_to_guest = {r['invite_id']: r['guest_id'] for r in guest_rows}
          proj_guests = {}
          for r in c.execute('SELECT invite_id, project_id FROM guest_projects').fetchall():
            gid = invite_to_guest.get(r['invite_id'])
            if gid is not None:
              proj_guests.setdefault(r['project_id'], set()).add(gid)
          task_guests = {}
          for r in c.execute('SELECT invite_id, task_id FROM guest_tasks').fetchall():
            gid = invite_to_guest.get(r['invite_id'])
            if gid is not None:
              task_guests.setdefault(r['task_id'], set()).add(gid)
          owner_handles = {'owner'}
          if owner and owner['handle']:
            owner_handles.add(owner['handle'])
          rows = c.execute(
            'SELECT m.id, m.sender_id, m.mentions, cv.kind, cv.project_id, cv.task_id '
            'FROM messages m JOIN conversations cv ON cv.id=m.conversation_id '
            "WHERE cv.kind IN ('project', 'task') AND m.mentions IS NOT NULL "
            "AND m.mentions != '' AND m.mentions != '[]'"
          ).fetchall()
          for m in rows:
            mentioned = {str(h).lower() for h in (loads(m['mentions'], []) or []) if isinstance(h, str)}
            if not mentioned:
              continue
            if owner and m['sender_id'] != owner['id'] and (mentioned & owner_handles):
              c.execute('INSERT OR IGNORE INTO message_mentions(message_id, principal_id) VALUES (?, ?)',
                        (m['id'], owner['id']))
            if guest_handles:
              scoped = set(proj_guests.get(m['project_id'], ()))
              if m['kind'] == 'task' and m['task_id'] is not None:
                scoped.update(task_guests.get(m['task_id'], ()))
              for gid in scoped:
                if gid != m['sender_id'] and guest_handles.get(gid) in mentioned:
                  c.execute('INSERT OR IGNORE INTO message_mentions(message_id, principal_id) VALUES (?, ?)',
                            (m['id'], gid))
          c.execute("UPDATE meta SET value='23' WHERE key='schema_version'")
        v = 23
      if v == 23:
        from .memory import migrate_v24_charters
        with self.tx() as c:
          migrate_v24_charters(c)
          c.execute("UPDATE meta SET value='24' WHERE key='schema_version'")
        v = 24
      if v == 24:
        with self.tx() as c:
          c.execute("""CREATE TABLE IF NOT EXISTS comment_threads (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id),
            parent_message_id INTEGER NOT NULL REFERENCES messages(id),
            quote_text TEXT NOT NULL,
            anchor_kind TEXT NOT NULL DEFAULT 'body' CHECK (anchor_kind IN ('body', 'question_card')),
            created_by INTEGER NOT NULL REFERENCES principals(id),
            default_target_id INTEGER REFERENCES principals(id),
            dismissed_at REAL,
            dismissed_by INTEGER REFERENCES principals(id),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
          )""")
          msg_cols = {r[1] for r in c.execute('PRAGMA table_info(messages)')}
          if 'comment_thread_id' not in msg_cols:
            c.execute('ALTER TABLE messages ADD COLUMN comment_thread_id INTEGER REFERENCES comment_threads(id)')
          c.execute('CREATE INDEX IF NOT EXISTS ix_comment_threads_parent ON comment_threads(parent_message_id, id)')
          c.execute('CREATE INDEX IF NOT EXISTS ix_comment_threads_conv ON comment_threads(conversation_id, parent_message_id, id)')
          c.execute('CREATE INDEX IF NOT EXISTS ix_messages_comment_thread ON messages(comment_thread_id, id) WHERE comment_thread_id IS NOT NULL')
          c.execute('CREATE INDEX IF NOT EXISTS ix_messages_conv_main ON messages(conversation_id, id) WHERE comment_thread_id IS NULL')
          c.execute('CREATE INDEX IF NOT EXISTS ix_messages_conv_comments ON messages(conversation_id, id) WHERE comment_thread_id IS NOT NULL')
          c.execute("UPDATE meta SET value='25' WHERE key='schema_version'")
        v = 25
      if v == 25:
        with self.tx() as c:
          task_cols = {r[1] for r in c.execute('PRAGMA table_info(tasks)')}
          if 'origin_message_id' not in task_cols:
            c.execute('ALTER TABLE tasks ADD COLUMN origin_message_id INTEGER REFERENCES messages(id)')
          hist_cols = {r[1] for r in c.execute('PRAGMA table_info(task_history)')}
          if 'stage' not in hist_cols:
            c.execute('ALTER TABLE task_history ADD COLUMN stage TEXT')
          if 'verdict' not in hist_cols:
            c.execute('ALTER TABLE task_history ADD COLUMN verdict TEXT')
          if 'source_message_id' not in hist_cols:
            c.execute('ALTER TABLE task_history ADD COLUMN source_message_id INTEGER REFERENCES messages(id)')
          if 'artifact_refs' not in hist_cols:
            c.execute('ALTER TABLE task_history ADD COLUMN artifact_refs TEXT')
          if 'visibility' not in hist_cols:
            c.execute("ALTER TABLE task_history ADD COLUMN visibility TEXT NOT NULL DEFAULT 'shared' "
                      "CHECK (visibility IN ('shared', 'internal'))")
          if 'idempotency_key' not in hist_cols:
            c.execute('ALTER TABLE task_history ADD COLUMN idempotency_key TEXT')
          c.execute('CREATE UNIQUE INDEX IF NOT EXISTS ix_task_history_idem '
                    'ON task_history(task_id, idempotency_key) WHERE idempotency_key IS NOT NULL')
          c.execute("UPDATE meta SET value='26' WHERE key='schema_version'")
        v = 26
      if v == 26:
        with self.tx() as c:
          for stmt in PINNED_MESSAGES_V27_STMTS:
            c.execute(stmt)
          c.execute("UPDATE meta SET value='27' WHERE key='schema_version'")
        v = 27
      if v == 27:
        from .memory import migrate_memory_consolidation_and_personal
        with self.tx() as c:
          migrate_memory_consolidation_and_personal(c)
          c.execute("UPDATE meta SET value='28' WHERE key='schema_version'")
        v = 28
      if v == 28:
        with self.tx() as c:
          cred_cols = {r[1] for r in c.execute('PRAGMA table_info(credentials)')}
          if 'audience' not in cred_cols:
            c.execute('ALTER TABLE credentials ADD COLUMN audience TEXT')
          if 'expires_at' not in cred_cols:
            c.execute('ALTER TABLE credentials ADD COLUMN expires_at REAL')
          for stmt in OAUTH_MCP_V29_STMTS:
            c.execute(stmt)
          c.execute("UPDATE meta SET value='29' WHERE key='schema_version'")
        v = 29
      if v == 29:
        with self.tx() as c:
          for stmt in TASK215_V30_STMTS:
            c.execute(stmt)
          c.execute("UPDATE meta SET value='30' WHERE key='schema_version'")
        v = 30
      if v == 30:
        with self.tx() as c:
          for stmt in OWNER_PREFS_V31_STMTS:
            c.execute(stmt)
          c.execute("UPDATE meta SET value='31' WHERE key='schema_version'")
        v = 31
      if v == 31:
        ddl = _schema_sql().split('-- Policy hooks v32 begin', 1)[1].split('-- Policy hooks v32 end', 1)[0]
        cols = {r[1] for r in self.conn.execute('PRAGMA table_info(messages)')}
        add = '' if 'hook_warnings' in cols else 'ALTER TABLE messages ADD COLUMN hook_warnings TEXT;'
        self.conn.executescript(
          'BEGIN IMMEDIATE;' + ddl + add + _seed_hooks_sql() +
          "UPDATE meta SET value='32' WHERE key='schema_version'; COMMIT;"
        )
        v = 32
      if v == 32:
        with self.tx() as c:
          p_cols = {r[1] for r in c.execute('PRAGMA table_info(principals)')}
          if 'mcp_read_all' not in p_cols:
            c.execute('ALTER TABLE principals ADD COLUMN mcp_read_all INTEGER NOT NULL DEFAULT 0 '
                      'CHECK (mcp_read_all IN (0, 1))')
          if 'mcp_read_all_granted_at' not in p_cols:
            c.execute('ALTER TABLE principals ADD COLUMN mcp_read_all_granted_at REAL')
          if 'mcp_read_all_granted_by' not in p_cols:
            c.execute('ALTER TABLE principals ADD COLUMN mcp_read_all_granted_by INTEGER')
          c.execute(TASK242_V33_TABLE)
          c.execute("UPDATE meta SET value='33' WHERE key='schema_version'")
        v = 33
      if v == 33:
        ddl = _schema_sql().split('-- MCP Events v34 begin', 1)[1].split('-- MCP Events v34 end', 1)[0]
        self.conn.executescript('BEGIN IMMEDIATE;' + ddl + "UPDATE meta SET value='34' WHERE key='schema_version'; COMMIT;")
        v = 34
      if v == 34:
        self._migrate_v35()
        v = 35
      if v == 35:
        self._migrate_v36()
        v = 36
      if v == 36:
        self._migrate_v37()
        v = 37
      if v == 37:
        self._migrate_v38()
        v = 38
      if v == 38:
        ddl = _schema_sql().split('-- Gantt corrections v39 begin', 1)[1].split('-- Gantt corrections v39 end', 1)[0]
        self.conn.executescript('BEGIN IMMEDIATE;' + ddl + "UPDATE meta SET value='39' WHERE key='schema_version'; COMMIT;")
        v = 39
      if v == 39:
        self._migrate_v40()
        v = 40
      if v == 40:
        self._migrate_v41()
        v = 41
      if v == 41:
        self._migrate_v42()
        v = 42
      if v == 42:
        self._migrate_v43()
        v = 43
      if v == 43:
        self._migrate_v44()
        v = 44
      if v == 44:
        self._migrate_v45(clock(), shell_days)
        v = 45
      if v == 45:
        self._migrate_v46()
        v = 46
      if v == 46:
        self._migrate_v47()
        v = 47
      if v == 47:
        self._migrate_v48()
        v = 48
      if v < 49:
        self._migrate_v49()
        v = 49
      if v < 50:
        self._migrate_v50()
        v = 50
      if v < 51:
        self._migrate_v51()
        v = 51
      if v < 52:
        self._migrate_v52()
        v = 52
      if v < 53:
        self._migrate_v53()
        v = 53
      if v < 54:
        self._migrate_v54()
        v = 54
      if v < 55:
        self._migrate_v55()
        v = 55
      if v < 56:
        self._migrate_v56()
        v = 56
      if v < 57:
        self._migrate_v57()
        v = 57
      if v < 58:
        self._migrate_v58()
        v = 58
      if v < 59:
        self._migrate_v59()
        v = 59
      if v < 60:
        self._migrate_v60()
        v = 60
      if v < 61:
        self._migrate_v61()
        v = 61
      if v < 62:
        self._migrate_v62()
        v = 62
      if v < 63:
        self._migrate_v63()
        v = 63
      if v < 64:
        self._migrate_v64()
        v = 64
      if v < 65:
        self._migrate_v65()
        v = 65
      if v < 66:
        self._migrate_v66()
        v = 66
      if v < 67:
        self._migrate_v67()
        v = 67
      if v < 68:
        self._migrate_v68()
        v = 68
      if v < 69:
        self._migrate_v69()
        v = 69
      if v < 70:
        self._migrate_v70()
        v = 70
      if v < 71:
        self._migrate_v71()
        v = 71
      if v < 72:
        self._migrate_v72()
        v = 72
      if v < 73:
        self._migrate_v73()
        v = 73
      if v < 74:
        self._migrate_v74()
        v = 74
      if v < 75:
        self._migrate_v75()
        v = 75
      if v < 76:
        self._migrate_v76()
        v = 76
      if v < 77:
        self._migrate_v77()
        v = 77
      if v < 78:
        self._migrate_v78()
        v = 78
      if v < 79:
        self._migrate_v79()
        v = 79
      if v < 80:
        self._migrate_v80()
        v = 80
      if v == SCHEMA_VERSION:
        if not self.conn.execute("SELECT 1 FROM meta WHERE key='account_secret'").fetchone():
          log.warning(
            'meta.account_secret missing on schema v%d database; regenerating secret '
            '(existing account keys will not match new check-ins)',
            SCHEMA_VERSION,
          )
          with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('account_secret', ?)",
                      (secrets.token_hex(32),))
        if not self.conn.execute("SELECT 1 FROM meta WHERE key='widget_share_secret'").fetchone():
          log.warning(
            'meta.widget_share_secret missing on schema v%d database; regenerating secret '
            '(existing widget share unlock cookies will require re-entry)',
            SCHEMA_VERSION,
          )
          with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('widget_share_secret', ?)",
                      (secrets.token_hex(32),))
        self.conn.execute(POOLS_ACCOUNT_KEY_INDEX_SQL)
        self.conn.execute(DELIVERY_ATTEMPTS_MSG_INDEX_SQL)
        amc_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(agent_model_config)')}
        if 'implicit_effort_request_id' not in amc_cols:
          self.conn.execute('ALTER TABLE agent_model_config ADD COLUMN implicit_effort_request_id TEXT')
        steer_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(agent_steer)')}
        if 'did_interrupt' not in steer_cols:
          self.conn.execute(
            'ALTER TABLE agent_steer ADD COLUMN did_interrupt INTEGER NOT NULL DEFAULT 0 CHECK (did_interrupt IN (0, 1))'
          )
      if v > SCHEMA_VERSION:
        raise RuntimeError(f'database schema {v} is newer than this server ({SCHEMA_VERSION})')

  def _migrate_v35(self):
    """Task #253: nullable subscription chat, outbox thread/coalescing columns, MCP seats advertise attachments.

    SQLite cannot drop NOT NULL, so a v34 subscriptions table is rebuilt. Foreign keys stay OFF for the rebuild (dropping
    the old table would otherwise cascade-delete the outbox rows that point at it) and are checked afterwards.
    """
    ddl = _schema_sql().split('-- MCP Events v34 begin', 1)[1].split('-- MCP Events v34 end', 1)[0]
    # i. Seat capabilities first, in a transaction of their own and idempotent: the version number below is bumped only
    # after this has committed, so a failure here is simply retried at the next start and never skipped.
    with self.tx() as c:
      for r in c.execute("SELECT principal_id, capabilities FROM presence WHERE connector='mcp'").fetchall():
        caps = loads(r['capabilities'], {}) or {}
        if caps.get('images') is not True or caps.get('files') is not True:
          caps.update(images=True, files=True)
          c.execute('UPDATE presence SET capabilities=? WHERE principal_id=?', (dumps(caps), r['principal_id']))
    # ii. The table changes and the version bump are one transaction.
    subs_cols = {r[1]: r for r in self.conn.execute('PRAGMA table_info(mcp_event_subscriptions)')}
    needs_rebuild = bool(subs_cols) and bool(subs_cols['conversation_id'][3])           # notnull flag
    out_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(mcp_event_outbox)')}
    self.conn.execute('PRAGMA foreign_keys=OFF')
    try:
      steps = ['BEGIN IMMEDIATE;']
      if needs_rebuild:
        keep = ', '.join(c for c in subs_cols)
        table = re.search(r'CREATE TABLE IF NOT EXISTS mcp_event_subscriptions \(.*?\n\);', ddl, re.S).group(0)
        # SQLite's own recipe: build the new table under another name, copy, drop the old one, then rename. Renaming
        # the OLD table first would rewrite the outbox's foreign key to point at the doomed copy.
        steps.append(table.replace('mcp_event_subscriptions', 'mcp_event_subscriptions_new', 1) + ';')
        steps.append(f'INSERT INTO mcp_event_subscriptions_new({keep}) SELECT {keep} FROM mcp_event_subscriptions;')
        steps.append('DROP TABLE mcp_event_subscriptions;')
        steps.append('ALTER TABLE mcp_event_subscriptions_new RENAME TO mcp_event_subscriptions;')
      for col in ('comment_thread_id', 'coalesced_into', 'payload_message_id', 'payload_count'):
        if col not in out_cols:
          steps.append(f'ALTER TABLE mcp_event_outbox ADD COLUMN {col} INTEGER;')
      steps.append(ddl)                                                                # indexes and anything still missing
      steps.append("UPDATE meta SET value='35' WHERE key='schema_version'; COMMIT;")
      self.conn.executescript(''.join(steps))
      # Only the tables rebuilt here: a database may carry older, unrelated violations that must not block a start.
      bad = (self.conn.execute('PRAGMA foreign_key_check(mcp_event_subscriptions)').fetchall()
             + self.conn.execute('PRAGMA foreign_key_check(mcp_event_outbox)').fetchall())
      if bad:
        log.warning('v35 migration: %d MCP Events row(s) point at missing parents', len(bad))
    finally:
      self.conn.execute('PRAGMA foreign_keys=ON')

  def _migrate_v36(self):
    """Task #260: watchdog columns, the Lyra system principal and the 'Hand the baton on' rule (in warn mode)."""
    t_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(tasks)')}
    p_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(projects)')}
    steps = ['BEGIN IMMEDIATE;']
    for name, ddl in (
        ('watchdog_enabled', 'INTEGER NOT NULL DEFAULT 0 CHECK (watchdog_enabled IN (0, 1))'),
        ('watchdog_idle_sec', 'INTEGER NOT NULL DEFAULT 900 CHECK (watchdog_idle_sec IN (600, 900, 1800, 3600, 7200))'),
        ('watchdog_nudges', 'INTEGER NOT NULL DEFAULT 0'),
        ('watchdog_last_nudge_at', 'REAL'),
        ('watchdog_tripped_at', 'REAL'),
        ('watchdog_dismissed_at', 'REAL')):
      if name not in t_cols:
        steps.append(f'ALTER TABLE tasks ADD COLUMN {name} {ddl};')
    if 'watchdog_default' not in p_cols:
      steps.append('ALTER TABLE projects ADD COLUMN watchdog_default INTEGER NOT NULL DEFAULT 0 '
                   'CHECK (watchdog_default IN (0, 1));')
    steps.append(_seed_handoff_rule_sql())
    steps.append("UPDATE meta SET value='36' WHERE key='schema_version'; COMMIT;")
    self.conn.executescript(''.join(steps))
    with self.tx() as c:
      seed_system_principal(c, time.time())

  def _migrate_v37(self):
    """Task #262: the fast-CI tables. Additive and idempotent (CREATE ... IF NOT EXISTS), one transaction with the bump."""
    ddl = _schema_sql().split('-- CI v37 begin', 1)[1].split('-- CI v37 end', 1)[0]
    self.conn.executescript('BEGIN IMMEDIATE;' + ddl + "UPDATE meta SET value='37' WHERE key='schema_version'; COMMIT;")

  def _migrate_v38(self):
    """Task #264: API spend (usage ledger, price overrides, reconciliations), the soft monthly cap on API pools and the
    connector release and billing mode on presence. Additive: the new columns are added only when missing, and the
    columns, tables and version bump are one transaction. scripts/downgrade_v38.py undoes it after exporting the data."""
    ddl = _schema_sql().split('-- Usage v38 begin', 1)[1].split('-- Usage v38 end', 1)[0]
    pool_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(pools)')}
    pres_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(presence)')}
    steps = ['BEGIN IMMEDIATE;']
    if 'monthly_cap_nusd' not in pool_cols:
      steps.append('ALTER TABLE pools ADD COLUMN monthly_cap_nusd INTEGER;')
    for col in ('connector_release', 'billing_mode'):
      if col not in pres_cols:
        steps.append(f'ALTER TABLE presence ADD COLUMN {col} TEXT;')
    steps.append(ddl)
    steps.append("UPDATE meta SET value='38' WHERE key='schema_version'; COMMIT;")
    self.conn.executescript(''.join(steps))

  def _migrate_v43(self):
    with self.tx() as c:
      cols = {r[1] for r in c.execute('PRAGMA table_info(guest_invites)')}
      if 'can_message_agents' not in cols:
        c.execute(
          'ALTER TABLE guest_invites ADD COLUMN can_message_agents '
          'INTEGER NOT NULL DEFAULT 0 CHECK (can_message_agents IN (0, 1))'
        )
      c.execute("UPDATE meta SET value='43' WHERE key='schema_version'")

  def _migrate_v44(self):
    ddl = _schema_sql().split('-- Federation v44 begin', 1)[1].split('-- Federation v44 end', 1)[0]
    self.conn.executescript('BEGIN IMMEDIATE;' + ddl + "UPDATE meta SET value='44' WHERE key='schema_version'; COMMIT;")

  def _migrate_v45(self, now, shell_days):
    from .guest_tokens import migrate_guest_origins
    ddl = _schema_sql().split('-- Guest origins v45 begin', 1)[1].split('-- Guest origins v45 end', 1)[0]
    with self.tx() as c:
      for statement in ddl.split(';'):
        if statement.strip():
          c.execute(statement)
      migrate_guest_origins(c, now, shell_days)
      c.execute("UPDATE meta SET value='45' WHERE key='schema_version'")

  def _migrate_v67(self):
    """Task #465: large files that arrive in parts, and files taken out of sent messages. Existing files stay as they are."""
    ddl = _schema_sql().split('-- Large files v67 begin', 1)[1].split('-- Large files v67 end', 1)[0]
    columns = {r[1] for r in self.conn.execute('PRAGMA table_info(attachments)')}
    steps = ['BEGIN IMMEDIATE;']
    for name, kind in (('removed_at', 'REAL'), ('removed_by', 'INTEGER')):
      if name not in columns:
        steps.append(f'ALTER TABLE attachments ADD COLUMN {name} {kind};')
    steps.append(ddl)
    steps.append("PRAGMA user_version=67; UPDATE meta SET value='67' WHERE key='schema_version'; COMMIT;")
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v68(self):
    """Task #461: widget lines in the Owner's desktop header. No widget is on to start with."""
    ddl = _schema_sql().split('-- Atrium bar v68 begin', 1)[1].split('-- Atrium bar v68 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=68; UPDATE meta SET value='68' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v69(self):
    """Task #473: per-guest isolated personal Atrium tables and triggers. Existing Guests start empty."""
    ddl = _schema_sql().split('-- Guest Atrium v69 begin', 1)[1].split('-- Guest Atrium v69 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=69; UPDATE meta SET value='69' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v70(self):
    """Task #472: durable non-blocking agent wakeups and cancellation audit log. Starts empty."""
    ddl = _schema_sql().split('-- Agent wakeups v70 begin', 1)[1].split('-- Agent wakeups v70 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=70; UPDATE meta SET value='70' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v79(self):
    """Rebuild the audit CHECK once. Keep its ids, high-water mark, indexes and triggers."""
    schema = _schema_sql()
    audit = schema[schema.index('CREATE TABLE IF NOT EXISTS screen_access_audit'):schema.index('-- Screen access v77 end')]
    lease = schema.split('-- Screen lease v79 begin', 1)[1].split('-- Screen lease v79 end', 1)[0]
    c = self.conn
    try:
      c.executescript("""BEGIN IMMEDIATE;
        CREATE TEMP TABLE saved_screen_seq AS SELECT * FROM sqlite_sequence WHERE name='screen_access_audit';
        CREATE TEMP TABLE saved_screen_audit AS SELECT * FROM screen_access_audit;
        DROP TABLE screen_access_audit;
        """ + audit + lease + """
        INSERT INTO screen_access_audit SELECT * FROM saved_screen_audit;
        UPDATE sqlite_sequence SET seq=max(seq,coalesce((SELECT seq FROM saved_screen_seq),0))
          WHERE name='screen_access_audit';
        -- Even an empty INSERT SELECT can create an AUTOINCREMENT row.
        DELETE FROM sqlite_sequence WHERE name='screen_access_audit' AND seq=0
          AND NOT EXISTS(SELECT 1 FROM saved_screen_seq);
        DROP TABLE saved_screen_seq;
        DROP TABLE saved_screen_audit;
      """)
      for table in ('screen_access_audit', 'screen_leases'):
        if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
          raise RuntimeError(f'screen migration failed foreign key check in {table}')
      c.execute("UPDATE meta SET value='79' WHERE key='schema_version'")
      c.execute('PRAGMA user_version=79')
      c.commit()
    except Exception:
      if c.in_transaction:
        c.rollback()
      raise

  def _migrate_v78(self):
    """Task #556: public read-only widget shares, share-scoped media, and cookie signing secret."""
    ddl = _schema_sql().split('-- Widget public shares v78 begin', 1)[1].split('-- Widget public shares v78 end', 1)[0]
    c = self.conn
    try:
      c.execute('BEGIN IMMEDIATE')
      buf = ''
      for line in ddl.splitlines(True):
        buf += line
        if sqlite3.complete_statement(buf):
          stmt = buf.strip()
          if stmt:
            c.execute(stmt)
          buf = ''
      if buf.strip():
        c.execute(buf.strip())
      c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('widget_share_secret', ?)",
                (secrets.token_hex(32),))
      for table in ('widget_shares', 'widget_share_media'):
        if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
          raise RuntimeError(f'widget shares migration failed foreign key check in {table}')
      c.execute("UPDATE meta SET value='78' WHERE key='schema_version'")
      c.execute('PRAGMA user_version=78')
      c.commit()
    except Exception:
      if c.in_transaction:
        c.rollback()
      raise

  def _migrate_v77(self):
    """Task #554: install eligibility and audit atomically, initially empty."""
    ddl = _schema_sql().split('-- Screen access v77 begin', 1)[1].split('-- Screen access v77 end', 1)[0]
    try:
      self.conn.executescript('BEGIN IMMEDIATE;' + ddl +
                              "PRAGMA user_version=77; UPDATE meta SET value='77' WHERE key='schema_version'; COMMIT;")
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v76(self):
    self._calendar_schema(76, 'important')

  def _migrate_v80(self):
    self._calendar_schema(80, 'critical')

  def _calendar_schema(self, version, sentinel):
    # Rebuild with the exact fresh DDL without cascading into parts, files or history.
    c = self.conn
    schema = _schema_sql()
    ddl = schema.split('-- Calendar v76 begin', 1)[1].split('-- Calendar v76 end', 1)[0]
    tables = ('calendar_entries', 'calendar_entry_history', 'calendar_entry_attachments')
    if version == 76:
      ddl = ddl.split('  -- Calendar v80 fields', 1)[0] + ddl.split('  -- End v80 fields\n', 1)[1]
    else:
      tables += ('calendar_reminders', 'calendar_reminder_deliveries')
    c.execute('PRAGMA foreign_keys=OFF')
    try:
      c.execute('BEGIN IMMEDIATE')
      columns = [r[1] for r in c.execute('PRAGMA table_info(calendar_entries)')]
      if sentinel not in columns:
        c.execute('CREATE TEMP TABLE cal_copy AS SELECT * FROM calendar_entries')
        seq = c.execute("SELECT seq FROM sqlite_sequence WHERE name='calendar_entries'").fetchone()
        c.execute('DROP TABLE calendar_entries')
        for stmt in ddl.split(';'):
          if stmt.strip():
            c.execute(stmt)
        c.execute(f"INSERT INTO calendar_entries({','.join(columns)}) SELECT * FROM cal_copy")
        c.execute('DROP TABLE cal_copy')
        if seq:
          c.execute("UPDATE sqlite_sequence SET seq=? WHERE name='calendar_entries'", (seq[0],))
      if version == 80:
        extra = schema.split('-- Calendar v80 begin', 1)[1].split('-- Calendar v80 end', 1)[0]
        for stmt in extra.split(';'):
          if stmt.strip():
            c.execute(stmt)
      # Only the rebuilt table and its dependants belong to this migration.
      # Legacy task history can contain references to tasks that no longer exist.
      for table in tables:
        if c.execute(f'PRAGMA foreign_key_check({table})').fetchone():
          raise RuntimeError(f'calendar migration failed foreign key check in {table}')
      c.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(version),))
      c.execute(f'PRAGMA user_version={version}')
      c.commit()
    except Exception:
      c.rollback()
      raise
    finally:
      c.execute('PRAGMA foreign_keys=ON')

  def _migrate_v75(self):
    """Task #548: install private drafts and audit atomically, initially empty."""
    ddl = _schema_sql().split('-- Shared drafts v75 begin', 1)[1].split('-- Shared drafts v75 end', 1)[0]
    try:
      self.conn.executescript('BEGIN IMMEDIATE;' + ddl +
                              "PRAGMA user_version=75; UPDATE meta SET value='75' WHERE key='schema_version'; COMMIT;")
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v74(self):
    """Task #536: add the private calendar and history atomically, initially empty."""
    from .calendar_v74 import ENTRIES
    ddl = ENTRIES + _schema_sql().split('-- Calendar v74 history', 1)[1].split('-- Calendar v74 end', 1)[0]
    try:
      self.conn.executescript('BEGIN IMMEDIATE;' + ddl +
                              "PRAGMA user_version=74; UPDATE meta SET value='74' WHERE key='schema_version'; COMMIT;")
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v73(self):
    """Install empty schedules. Older upgrades may already have the current wakeup columns."""
    ddl = _schema_sql().split('-- Recurring wakeups v73 begin', 1)[1].split('-- Recurring wakeups v73 end', 1)[0]
    columns = {r[1] for r in self.conn.execute('PRAGMA table_info(agent_wakeups)')}
    steps = ['BEGIN IMMEDIATE;']
    if 'schedule_id' not in columns:
      steps.append('ALTER TABLE agent_wakeups ADD COLUMN schedule_id INTEGER '
                   'REFERENCES agent_wakeup_schedules(id) ON DELETE SET NULL;')
    if 'scheduled_for' not in columns:
      steps.append('ALTER TABLE agent_wakeups ADD COLUMN scheduled_for REAL;')
    # Install the same outcome trigger as a fresh database even on partial upgrades.
    steps.append('DROP TRIGGER IF EXISTS agent_wakeup_schedule_outcome;')
    try:
      self.conn.executescript(''.join(steps) + ddl +
                              "PRAGMA user_version=73; UPDATE meta SET value='73' WHERE key='schema_version'; COMMIT;")
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v72(self):
    """Give each independent code stream one baseline, including ended widgets and groups without a lead."""
    ddl = _schema_sql().split('-- Widget code revisions v72 begin', 1)[1].split('-- Widget code revisions v72 end', 1)[0]
    try:
      self.conn.executescript('BEGIN IMMEDIATE;' + ddl)
      # Even a zero-row INSERT into an AUTOINCREMENT table creates an sqlite_sequence
      # entry. Leave that metadata untouched when upgrading a database without widgets.
      if self.conn.execute('SELECT 1 FROM widget_states LIMIT 1').fetchone():
        self.conn.execute("""
          INSERT INTO widget_code_revisions
            (widget_message_id,seq,widget_rev,bundle_sha256,title,summary,actor_kind,actor_principal_id,created_at)
          SELECT w.message_id,1,w.rev,w.bundle_sha256,w.title,w.summary,
                 CASE WHEN w.author_principal_id IS NULL THEN 'system' ELSE 'principal' END,w.author_principal_id,w.updated_at
          FROM widget_states w
          WHERE NOT EXISTS (SELECT 1 FROM widget_code_links WHERE message_id=w.message_id)
            AND NOT EXISTS (SELECT 1 FROM widget_code_revisions WHERE widget_message_id=w.message_id)
        """)
      if self.conn.execute('SELECT 1 FROM widget_code_groups LIMIT 1').fetchone():
        self.conn.execute("""
          INSERT INTO widget_code_revisions
            (code_group_id,seq,widget_rev,bundle_sha256,title,summary,actor_kind,created_at)
          SELECT g.id,1,w.rev,g.bundle_sha256,COALESCE(w.title,'Shared widget'),'', 'system',g.updated_at
          FROM widget_code_groups g LEFT JOIN widget_states w ON w.message_id=g.lead_message_id
          WHERE NOT EXISTS (SELECT 1 FROM widget_code_revisions WHERE code_group_id=g.id)
        """)
      self.conn.execute('PRAGMA user_version=72')
      self.conn.execute("UPDATE meta SET value='72' WHERE key='schema_version'")
      self.conn.commit()
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v71(self):
    """Task #465 step 2: external WebDAV storage tables. Switched off until the Owner configures one."""
    ddl = _schema_sql().split('-- External store v71 begin', 1)[1].split('-- External store v71 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=71; UPDATE meta SET value='71' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise
  def _migrate_v66(self):
    """Task #456: static widgets people put in their chat's Widgets list. None are in it to start with."""
    steps = ['BEGIN IMMEDIATE;']
    if 'quick_listed' not in {r[1] for r in self.conn.execute('PRAGMA table_info(widget_states)')}:
      steps.append('ALTER TABLE widget_states ADD COLUMN quick_listed '
                   'INTEGER NOT NULL DEFAULT 0 CHECK (quick_listed IN (0, 1));')
    steps.append("PRAGMA user_version=66; UPDATE meta SET value='66' WHERE key='schema_version'; COMMIT;")
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v65(self):
    """Task #437: records and reactions for widgets, and settings for idle visits. Existing widgets start with none."""
    ddl = _schema_sql().split('-- Widget records v65 begin', 1)[1].split('-- Widget records v65 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=65; UPDATE meta SET value='65' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v64(self):
    """Task #433: widgets in several chats can share one code bundle. Existing widgets stay unlinked."""
    ddl = _schema_sql().split('-- Shared widget code v64 begin', 1)[1].split('-- Shared widget code v64 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=64; UPDATE meta SET value='64' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v63(self):
    """Task #424: allow anchor_kind='widget' and optional anchor_section on comment_threads.

    SQLite cannot widen a CHECK constraint in place, so comment_threads is rebuilt with
    foreign keys disabled (otherwise DROP TABLE would cascade-delete comment_thread_participants)
    and both indexes are recreated before re-enabling foreign keys.
    """
    schema = _schema_sql()
    table_ddl = re.search(r'CREATE TABLE IF NOT EXISTS comment_threads \(.*?\n\);', schema, re.S).group(0)
    cols = [r[1] for r in self.conn.execute('PRAGMA table_info(comment_threads)')]
    keep = ', '.join(cols)
    self.conn.execute('PRAGMA foreign_keys=OFF')
    try:
      steps = [
        'BEGIN IMMEDIATE;',
        table_ddl.replace('comment_threads', 'comment_threads_new', 1),
        f'INSERT INTO comment_threads_new({keep}) SELECT {keep} FROM comment_threads;',
        'DROP TABLE comment_threads;',
        'ALTER TABLE comment_threads_new RENAME TO comment_threads;',
        'CREATE INDEX IF NOT EXISTS ix_comment_threads_parent ON comment_threads(parent_message_id, id);',
        'CREATE INDEX IF NOT EXISTS ix_comment_threads_conv ON comment_threads(conversation_id, parent_message_id, id);',
        "UPDATE meta SET value='63' WHERE key='schema_version';",
        'PRAGMA user_version=63;',
        'COMMIT;',
      ]
      self.conn.executescript('\n'.join(steps))
      bad = (self.conn.execute('PRAGMA foreign_key_check(comment_threads)').fetchall()
             + self.conn.execute('PRAGMA foreign_key_check(comment_thread_participants)').fetchall()
             + self.conn.execute('PRAGMA foreign_key_check(messages)').fetchall())
      if bad:
        log.warning('v63 migration: %d comment row(s) point at missing parents', len(bad))
    finally:
      self.conn.execute('PRAGMA foreign_keys=ON')

  def _migrate_v62(self):
    """Existing comments use amber and have no invented selection coordinates."""
    schema = _schema_sql()
    cols = schema.split('CREATE TABLE IF NOT EXISTS comment_threads (', 1)[1].split('\n);', 1)[0]
    grants = schema.split('-- Comment grants begin', 1)[1].split('-- Comment grants end', 1)[0]
    with self.tx() as c:
      current = {r[1] for r in c.execute('PRAGMA table_info(comment_threads)')}
      for spec in cols.splitlines():
        if spec.strip():
          col = spec.strip().split()[0]
          if col != 'anchor_section' and col not in current:
            c.execute('ALTER TABLE comment_threads ADD COLUMN ' + spec.strip().rstrip(','))
      c.execute(grants)
      c.execute("UPDATE meta SET value='62' WHERE key='schema_version'")
      c.execute('PRAGMA user_version=62')

  def _migrate_v61(self):
    """Task #413: scoped widget collaborators, edit leases, end metadata, and lifecycle audit."""
    ddl = _schema_sql().split('-- Widget edit reopen v61 begin', 1)[1].split('-- Widget edit reopen v61 end', 1)[0]
    ws_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(widget_states)')}
    wc_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(widget_collaborators)')}
    steps = ['BEGIN IMMEDIATE;']
    if 'ended_reason' not in ws_cols:
      steps.append(
        'ALTER TABLE widget_states ADD COLUMN ended_reason TEXT '
        "CHECK (ended_reason IS NULL OR ended_reason IN ('controller','guest_revoked','guest_removed','owner'));"
      )
    if 'ended_by_principal_id' not in ws_cols:
      steps.append(
        'ALTER TABLE widget_states ADD COLUMN ended_by_principal_id INTEGER REFERENCES principals(id);'
      )
    if 'scope' not in wc_cols:
      steps.append(
        'CREATE TABLE widget_collaborators_v61 ('
        'id INTEGER PRIMARY KEY,'
        'message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,'
        'principal_id INTEGER REFERENCES principals(id) ON DELETE CASCADE,'
        "effect TEXT NOT NULL CHECK (effect IN ('allow','deny')),"
        "scope TEXT NOT NULL DEFAULT 'state' CHECK (scope IN ('state','code')),"
        'granted_by INTEGER NOT NULL REFERENCES principals(id),'
        'granted_at REAL NOT NULL,'
        "CHECK (principal_id IS NOT NULL OR scope = 'state'));"
        'INSERT INTO widget_collaborators_v61(id,message_id,principal_id,effect,scope,granted_by,granted_at) '
        "SELECT id,message_id,principal_id,effect,'state',granted_by,granted_at FROM widget_collaborators;"
        'DROP TABLE widget_collaborators;'
        'ALTER TABLE widget_collaborators_v61 RENAME TO widget_collaborators;'
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_person '
        'ON widget_collaborators(message_id, principal_id) WHERE principal_id IS NOT NULL;'
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_everyone '
        'ON widget_collaborators(message_id) WHERE principal_id IS NULL;'
      )
    steps.append(ddl)
    steps.append("PRAGMA user_version=61; UPDATE meta SET value='61' WHERE key='schema_version'; COMMIT;")
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      if self.conn.in_transaction:
        self.conn.rollback()
      raise

  def _migrate_v60(self):
    """Task #401: Owner-only Atrium remote widget pins side table, atrium_local_rev, and cascade triggers."""
    ddl = _schema_sql().split('-- Atrium remote items v60 begin', 1)[1].split('-- Atrium remote items v60 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=60; UPDATE meta SET value='60' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v59(self):
    """Task #397: Compact small-message coalescing metadata side table and indexes."""
    ddl = _schema_sql().split('-- Compact runs v59 begin', 1)[1].split('-- Compact runs v59 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=59; UPDATE meta SET value='59' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v58(self):
    """Task #391: Atrium custom icon library (atrium_custom_icons), append-only audit, and atrium_icons_rev."""
    ddl = _schema_sql().split('-- Atrium custom icons v58 begin', 1)[1].split('-- Atrium custom icons v58 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=58; UPDATE meta SET value='58' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v57(self):
    """Task #381: Curated globally unique widget_names table, conv widget partial index, and cancel trigger."""
    ddl = _schema_sql().split('-- Widget UX v57 begin', 1)[1].split('-- Widget UX v57 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      MESSAGES_WIDGET_INDEX_SQL,
      "PRAGMA user_version=57; UPDATE meta SET value='57' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v56(self):
    """Task #382: Widget-scoped media attachment bindings (widget_attachments)."""
    ddl = _schema_sql().split('-- Widget media v56 begin', 1)[1].split('-- Widget media v56 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=56; UPDATE meta SET value='56' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v55(self):
    """Task #377: Atrium widget launcher folders, pinned items, append-only audit, and atrium_rev."""
    ddl = _schema_sql().split('-- Atrium v55 begin', 1)[1].split('-- Atrium v55 end', 1)[0]
    steps = [
      'BEGIN IMMEDIATE;',
      ddl,
      "PRAGMA user_version=55; UPDATE meta SET value='55' WHERE key='schema_version'; COMMIT;",
    ]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v54(self):
    """Task #373: Widget P2P audio assets, audio_source bot scope, and allow_guest_audio toggle."""
    ddl = _schema_sql().split('-- Widget audio v54 begin', 1)[1].split('-- Widget audio v54 end', 1)[0]
    bt_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(widget_bot_tokens)')}
    ws_cols = {r[1] for r in self.conn.execute('PRAGMA table_info(widget_states)')}
    steps = ['BEGIN IMMEDIATE;']
    if 'scope_audio_source' not in bt_cols:
      steps.append(
        'ALTER TABLE widget_bot_tokens ADD COLUMN scope_audio_source '
        'INTEGER NOT NULL DEFAULT 0 CHECK (scope_audio_source IN (0, 1));'
      )
    if 'allow_guest_audio' not in ws_cols:
      steps.append(
        'ALTER TABLE widget_states ADD COLUMN allow_guest_audio '
        'INTEGER NOT NULL DEFAULT 0 CHECK (allow_guest_audio IN (0, 1));'
      )
    steps.append(ddl)
    steps.append("PRAGMA user_version=54; UPDATE meta SET value='54' WHERE key='schema_version'; COMMIT;")
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v53(self):
    """Task #369: Read-only connector_host_config table bound to connector_instance_id."""
    ddl = _schema_sql().split('-- Connector host config v53 begin', 1)[1].split('-- Connector host config v53 end', 1)[0]
    steps = ['BEGIN IMMEDIATE;', ddl, "PRAGMA user_version=53; UPDATE meta SET value='53' WHERE key='schema_version'; COMMIT;"]
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v52(self):
    """Task #368: Ephemeral widget bot tokens, checkpoints, wakes, events, quiet actions, and bot attribution."""
    schema = _schema_sql()
    ddl_tables = schema.split('-- Widget bots v52 begin', 1)[1].split('-- Widget bots v52 end', 1)[0]
    ddl_indexes = schema.split('-- Widget bots v52 indexes begin', 1)[1].split('-- Widget bots v52 indexes end', 1)[0]
    steps = ['BEGIN IMMEDIATE;', ddl_tables]
    alters = (
      ('widget_states', 'quiet_actions INTEGER NOT NULL DEFAULT 0 CHECK (quiet_actions IN (0, 1))'),
      ('widget_states', 'allow_collab_with_bot INTEGER NOT NULL DEFAULT 0 CHECK (allow_collab_with_bot IN (0, 1))'),
      ('widget_states', "last_edited_by_kind TEXT CHECK (last_edited_by_kind IS NULL OR last_edited_by_kind IN ('principal', 'bot'))"),
      ('widget_states', 'last_edited_by_bot_token_id INTEGER'),
      ('widget_states', 'last_edited_by_bot_label TEXT'),
      ('widget_actions', 'claimed_by_bot_id INTEGER REFERENCES widget_bot_tokens(id) ON DELETE SET NULL'),
      ('widget_actions', 'lease_until REAL'),
      ('widget_actions', 'attempts INTEGER NOT NULL DEFAULT 0'),
      ('widget_actions', "delivery_target TEXT NOT NULL DEFAULT 'controller' CHECK (delivery_target IN ('controller', 'bot'))"),
      ('widget_actions', 'quiet INTEGER NOT NULL DEFAULT 0 CHECK (quiet IN (0, 1))'),
      ('widget_chat_messages', "sender_kind TEXT NOT NULL DEFAULT 'principal' CHECK (sender_kind IN ('principal', 'bot'))"),
      ('widget_chat_messages', 'bot_token_id INTEGER'),
      ('widget_chat_messages', 'bot_label TEXT'),
      ('widget_state_audit', "actor_kind TEXT NOT NULL DEFAULT 'principal' CHECK (actor_kind IN ('principal', 'bot'))"),
      ('widget_state_audit', 'bot_token_id INTEGER'),
      ('widget_state_audit', 'bot_label TEXT'),
    )
    existing_map = {}
    for table, column in alters:
      if table not in existing_map:
        existing_map[table] = {r[1] for r in self.conn.execute(f'PRAGMA table_info({table})')}
      if column.split()[0] not in existing_map[table]:
        steps.append(f'ALTER TABLE {table} ADD COLUMN {column};')
    steps.extend((ddl_indexes, "PRAGMA user_version=52; UPDATE meta SET value='52' WHERE key='schema_version'; COMMIT;"))
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v51(self):
    """Enable collaboration only by explicit grant. Historical widgets have no editor or audit entries."""
    schema = _schema_sql()
    ddl = schema.split('-- Widget collaboration v51 begin', 1)[1].split('-- Widget collaboration v51 end', 1)[0]
    steps = ['BEGIN IMMEDIATE;']
    invite_flag = 'can_edit_widget_state INTEGER NOT NULL DEFAULT 0 CHECK (can_edit_widget_state IN (0, 1))'
    for table, column in (
        ('guest_invites', invite_flag),
        ('guest_tokens', invite_flag),
        ('guest_projects', 'edit_widget_state INTEGER NOT NULL DEFAULT 0 CHECK (edit_widget_state IN (0, 1))'),
        ('guest_tasks', 'edit_widget_state INTEGER DEFAULT NULL CHECK '
                        '(edit_widget_state IS NULL OR edit_widget_state IN (0, 1))'),
        ('widget_states', 'last_edited_by_principal_id INTEGER REFERENCES principals(id)'),
        ('widget_states', 'last_edited_at REAL'),
    ):
      # Earlier migrations may already have created these tables from the current schema.
      existing = {r[1] for r in self.conn.execute(f'PRAGMA table_info({table})')}
      if column.split()[0] not in existing:
        steps.append(f'ALTER TABLE {table} ADD COLUMN {column};')
    steps.extend((ddl, "PRAGMA user_version=51; UPDATE meta SET value='51' WHERE key='schema_version'; COMMIT;"))
    try:
      self.conn.executescript(''.join(steps))
    except Exception:
      self.conn.rollback()
      raise

  def _migrate_v50(self):
    """Task #365: Guest wake matrix, per-Guest/token live widget toggles, and widget authorship provenance."""
    ddl = _schema_sql().split('-- Guest matrix v50 begin', 1)[1].split('-- Guest matrix v50 end', 1)[0]
    additions = (
      ('guest_tokens', (
        ('can_create_live_widget', 'INTEGER NOT NULL DEFAULT 0 CHECK (can_create_live_widget IN (0, 1))'),
      )),
      ('guest_invites', (
        ('can_create_live_widget', 'INTEGER NOT NULL DEFAULT 0 CHECK (can_create_live_widget IN (0, 1))'),
      )),
      ('guest_projects', (
        ('wake', "TEXT NOT NULL DEFAULT 'all' CHECK (wake IN ('all','listed','none'))"),
      )),
      ('guest_tasks', (
        ('wake', "TEXT NOT NULL DEFAULT 'inherit' CHECK (wake IN ('inherit','all','listed','none'))"),
        ('grant_mode', "TEXT NOT NULL DEFAULT 'direct' CHECK (grant_mode IN ('direct','inherit_restriction','legacy_direct'))"),
      )),
      ('widget_states', (
        ('original_creator_principal_id', 'INTEGER REFERENCES principals(id)'),
        ('author_principal_id', 'INTEGER REFERENCES principals(id)'),
        ('created_via_token', 'INTEGER NOT NULL DEFAULT 0 CHECK (created_via_token IN (0, 1))'),
      )),
      ('widget_actions', (
        ('authority', "TEXT CHECK (authority IS NULL OR authority = 'guest')"),
      )),
    )
    steps = ['BEGIN IMMEDIATE;']
    had_grant_mode = 'grant_mode' in {r[1] for r in self.conn.execute('PRAGMA table_info(guest_tasks)')}
    for table, cols in additions:
      existing = {r[1] for r in self.conn.execute(f'PRAGMA table_info({table})')}
      for col, col_ddl in cols:
        if col not in existing:
          steps.append(f'ALTER TABLE {table} ADD COLUMN {col} {col_ddl};')
    if not had_grant_mode:
      # Migrated pre-v50 standalone task rows keep legacy 'all' wakeup when can_message_agents=1.
      steps.append("UPDATE guest_tasks SET grant_mode='legacy_direct';")
    steps.append(
      'UPDATE widget_states SET '
      'original_creator_principal_id = COALESCE(original_creator_principal_id, '
      '(SELECT uploader_principal_id FROM widget_uploads WHERE bound_message_id = widget_states.message_id), '
      '(SELECT sender_id FROM messages WHERE id = widget_states.message_id)), '
      'author_principal_id = COALESCE(author_principal_id, '
      '(SELECT uploader_principal_id FROM widget_uploads WHERE bound_message_id = widget_states.message_id), '
      '(SELECT sender_id FROM messages WHERE id = widget_states.message_id)) '
      'WHERE original_creator_principal_id IS NULL OR author_principal_id IS NULL;'
    )
    steps.append(ddl)
    steps.append("UPDATE meta SET value='50' WHERE key='schema_version'; COMMIT;")
    self.conn.executescript(''.join(steps))

  def _migrate_v49(self):
    ddl = _schema_sql().split('-- Widget chat v49 begin', 1)[1].split('-- Widget chat v49 end', 1)[0]
    with self.tx() as c:
      for table in ('widget_chat_messages', 'widget_chat_receipts'):
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", ('v49_' + table,)).fetchone():
          c.execute(f'ALTER TABLE v49_{table} RENAME TO {table}')
      for statement in ddl.split(';'):
        if statement.strip():
          c.execute(statement)
      c.execute("UPDATE meta SET value='49' WHERE key='schema_version'")

  def _migrate_v48(self):
    ddl = _schema_sql().split('-- Widgets v48 begin', 1)[1].split('-- Widgets v48 end', 1)[0]
    existing = {r[1] for r in self.conn.execute('PRAGMA table_info(messages)')}
    cols = ("message_kind TEXT NOT NULL DEFAULT 'text' CHECK (message_kind IN ('text','widget','widget_action'))",
            'widget_message_id INTEGER REFERENCES messages(id)')
    add = ''.join('ALTER TABLE messages ADD COLUMN ' + col + ';' for col in cols if col.split()[0] not in existing)
    self.conn.executescript('BEGIN IMMEDIATE;' + add + ddl +
                            "UPDATE meta SET value='48' WHERE key='schema_version'; COMMIT;")

  def _migrate_v47(self):
    """Existing rows are ordinary tasks. Only an explicit v47 rollback leaves a Thread archive."""
    ddl = _schema_sql().split('-- Threads v47 begin', 1)[1].split('-- Threads v47 end', 1)[0]
    with self.tx() as c:
      if 'kind' not in {r[1] for r in c.execute('PRAGMA table_info(tasks)')}:
        c.execute("ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'thread'))")
      c.execute(ddl)
      if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v47_threads'").fetchone():
        # Never silently discard a v46 edit. Recovery requires reconciling it against the offline backup.
        if c.execute("""SELECT 1 FROM v47_threads a LEFT JOIN tasks t ON t.id=a.task_id
                        WHERE t.id IS NULL OR t.version!=a.version OR t.project_id!=a.project_id
                        OR t.status!=CASE a.thread_status WHEN 'closed' THEN 'cancelled' ELSE 'open' END
                        OR t.active_worker_principal_id IS NOT NULL OR t.watchdog_enabled!=0
                        OR t.blocked_reason IS NOT NULL OR t.priority!=0 LIMIT 1""").fetchone():
          raise RuntimeError('Thread changed during schema 46 rollback. Reconcile with the backup before upgrading.')
        c.execute("""UPDATE tasks SET kind='thread',status=(SELECT thread_status FROM v47_threads WHERE task_id=tasks.id)
                     WHERE id IN (SELECT task_id FROM v47_threads)""")
        c.execute("""INSERT INTO task_restore_settings
                     (task_id,status,priority,blocked_reason,watchdog_enabled,watchdog_idle_sec,started_at,completed_at)
                     SELECT task_id,status,priority,blocked_reason,watchdog_enabled,watchdog_idle_sec,started_at,completed_at
                     FROM v47_threads WHERE status IS NOT NULL""")
        if c.execute("""SELECT 1 FROM v47_thread_history a LEFT JOIN task_history h ON h.id=a.id
                        WHERE h.id IS NULL OR a.task_id!=h.task_id
                        OR h.status IS NOT CASE a.status WHEN 'closed' THEN 'cancelled' ELSE a.status END
                        OR h.summary IS NOT CASE h.kind WHEN 'blocked' THEN 'Blocked' ELSE a.summary END
                        OR h.detail IS NOT CASE h.kind WHEN 'blocked' THEN NULL ELSE a.detail END LIMIT 1""").fetchone():
          raise RuntimeError('Thread history changed during rollback. Reconcile with the backup before upgrading.')
        c.execute("""UPDATE task_history SET (status,summary,detail)=(
                       SELECT status,summary,detail FROM v47_thread_history WHERE id=task_history.id)
                     WHERE id IN (SELECT id FROM v47_thread_history)""")
        c.execute('DROP TABLE v47_thread_history')
        c.execute('DROP TABLE v47_threads')
      c.execute("UPDATE meta SET value='47' WHERE key='schema_version'")

  def _migrate_v46(self):
    """Task #329: indexes for bounded event pruning and for clearing finished progress payloads (additive only)."""
    ddl = _schema_sql().split('-- Retention v46 begin', 1)[1].split('-- Retention v46 end', 1)[0]
    with self.tx() as c:
      for statement in ddl.split(';'):
        if statement.strip():
          c.execute(statement)
      c.execute("UPDATE meta SET value='46' WHERE key='schema_version'")

  def _migrate_v42(self):
    ddl = _schema_sql().split('-- Skills v42 begin', 1)[1].split('-- Skills v42 end', 1)[0]
    self.conn.executescript('BEGIN IMMEDIATE;' + ddl + "UPDATE meta SET value='42' WHERE key='schema_version'; COMMIT;")

  def _migrate_v41(self):
    schema = _schema_sql()
    ddl = schema.split('-- Guest API v41 begin', 1)[1].split('-- Guest API v41 end', 1)[0]
    if 'source' not in {r[1] for r in self.conn.execute('PRAGMA table_info(messages)')}:
      ddl += ("ALTER TABLE messages ADD COLUMN source TEXT NOT NULL DEFAULT 'human' "
              "CHECK (source IN ('human','guest_api','guest_mcp'));")
    self.conn.executescript('BEGIN IMMEDIATE;' + ddl + """
      INSERT OR IGNORE INTO guest_tokens(principal_id, updated_at)
        SELECT id, CAST(strftime('%s','now') AS REAL) FROM principals WHERE kind='guest';
      UPDATE meta SET value='41' WHERE key='schema_version';
      COMMIT;""")

  def _migrate_v40(self):
    """Keep v39 ledger rows in place. Rebuild only the bill table to allow NULL USD and token fields."""
    schema = _schema_sql()
    ddl = schema.split('-- Billing v40 begin', 1)[1].split('-- Billing v40 end', 1)[0]
    with self.tx() as c:
      for table, additions in (
          ('pools', ('monthly_cap_nanos INTEGER', 'monthly_cap_currency TEXT')),
          ('usage_ledger', ("currency TEXT NOT NULL DEFAULT 'USD'", 'cost_nanos INTEGER', 'cost_amount_nanos INTEGER',
                            'cost_currency TEXT', 'usage_missing INTEGER NOT NULL DEFAULT 0 CHECK (usage_missing IN (0, 1))',
                            'usage_source TEXT'))):
        existing = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
        for col in additions:
          if col.split()[0] not in existing:
            c.execute(f'ALTER TABLE {table} ADD COLUMN {col}')
      cols = [r[1] for r in c.execute('PRAGMA table_info(billing_reconciliations)')]
      if 'official_nanos' not in cols:
        # Self-references must point at the copy, including chains of corrections.
        table = re.search(r'CREATE TABLE IF NOT EXISTS billing_reconciliations \(.*?\n\);', schema, re.S).group()
        c.execute(table.replace('billing_reconciliations', 'bills_v40'))
        names = ','.join(cols)
        c.execute(f'INSERT INTO bills_v40({names}) SELECT {names} FROM billing_reconciliations')
        c.execute('DROP TABLE billing_reconciliations')
        c.execute('ALTER TABLE bills_v40 RENAME TO billing_reconciliations')
        c.execute('CREATE INDEX idx_billing_recon_pool ON billing_reconciliations(pool_id, period_end)')
      for statement in ddl.split(';'):
        if statement.strip():
          c.execute(statement)
      prior_caps = c.execute('SELECT id,monthly_cap_nusd FROM pools WHERE monthly_cap_nusd IS NOT NULL '
                             'AND NOT EXISTS (SELECT 1 FROM pool_caps WHERE pool_id=pools.id)').fetchall()
      c.executemany("INSERT INTO pool_caps(pool_id,currency,cap_nanos,effective_from) VALUES (?,'USD',?,0)", prior_caps)
      c.execute("UPDATE meta SET value='40' WHERE key='schema_version'")

  # --- access --------------------------------------------------------------

  def _state(self):
    t = self._tls
    if not hasattr(t, 'reads'):
      t.reads, t.tx = [], 0
    return t

  def _open_reader(self):
    c = sqlite3.connect(self._ro_uri, uri=True, check_same_thread=False, isolation_level=None, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    c.execute('PRAGMA busy_timeout=5000')
    c.execute('PRAGMA temp_store=MEMORY')
    if self._trace is not None:
      c.set_trace_callback(self._trace)
    return c

  def _take_reader(self):
    """An idle read connection, a new one while the pool has room, or None (the caller uses the write connection)."""
    with self._pool_lock:
      if self._closed:
        raise sqlite3.ProgrammingError('Cannot operate on a closed database.')
      if self._read_idle:
        c = self._read_idle.pop()
      elif len(self._read_all) >= READ_POOL_MAX:
        return None
      else:
        c = self._open_reader()
        self._read_all.append(c)
      self._leased += 1
      return c

  def _give_reader(self, c, healthy=True):
    """Return a leased reader; one left inside a transaction (or returned after close()) is closed, not pooled."""
    healthy = healthy and not c.in_transaction
    with self._pool_lock:
      self._leased -= 1
      keep = healthy and not self._closed
      if keep:
        self._read_idle.append(c)
      elif c in self._read_all:
        self._read_all.remove(c)
      self._pool_cv.notify_all()
    if not keep:
      try:
        c.close()
      except sqlite3.Error:
        pass

  def _shares_write_conn(self, t):
    held = getattr(self.lock, 'held', None)     # a lock swapped in without held() keeps the old, locked reads
    return t.tx > 0 or held is None or held() or not self._file_backed

  @contextmanager
  def try_read_pool(self):
    """Borrow a pooled read-only WAL snapshot without falling back to db.lock.

    Yields None when all READ_POOL_MAX readers are occupied or the thread already holds a
    write/lock context, so background scans never stall writers. For in-memory databases
    (which have no separate read pool), yields the shared connection under db.lock.
    """
    t = self._state()
    if not self._file_backed:
      if t.reads:
        yield t.reads[-1]
        return
      with self.lock:
        t.reads.append(self._write_conn)
        try:
          yield self._write_conn
        finally:
          t.reads.pop()
      return
    if t.reads or self._shares_write_conn(t):
      yield None
      return
    c = self._take_reader()
    if c is None:
      yield None
      return
    t.reads.append(c)
    healthy = True
    try:
      c.execute('BEGIN')
      try:
        yield c
      finally:
        try:
          c.execute('ROLLBACK')
        except sqlite3.Error:
          healthy = False
    finally:
      t.reads.pop()
      self._give_reader(c, healthy)

  @contextmanager
  def read(self):
    """One consistent snapshot; yields the connection (see the class rules)."""
    t = self._state()
    if t.reads:
      t.reads.append(t.reads[-1])
      try:
        yield t.reads[-1]
      finally:
        t.reads.pop()
      return
    c = None if self._shares_write_conn(t) else self._take_reader()
    if c is None:
      with self.lock:
        t.reads.append(self._write_conn)
        try:
          yield self._write_conn
        finally:
          t.reads.pop()
      return
    t.reads.append(c)
    healthy = True
    try:
      c.execute('BEGIN')
      try:
        yield c
      finally:
        try:
          c.execute('ROLLBACK')          # read-only: ends the snapshot
        except sqlite3.Error:            # never mask the body's own exception; the reader is dropped below
          healthy = False
    finally:
      t.reads.pop()
      self._give_reader(c, healthy)

  @contextmanager
  def _reader(self):
    t = self._state()
    if t.reads:
      yield t.reads[-1]
      return
    c = None if self._shares_write_conn(t) else self._take_reader()
    if c is None:
      with self.lock:
        yield self._write_conn
      return
    try:
      yield c
    finally:
      self._give_reader(c)

  @contextmanager
  def tx(self):
    """Exclusive write transaction; yields the connection."""
    t = self._state()
    if t.reads:
      raise RuntimeError('db.tx() inside db.read(): start the write outside the read snapshot')
    with self.lock:
      self._write_conn.execute('BEGIN IMMEDIATE')
      t.tx += 1
      try:
        yield self._write_conn
      except BaseException:
        self._end_failed_tx()           # never raises: the original error is the one to propagate
        raise
      else:
        self._write_conn.execute('COMMIT')
      finally:
        t.tx -= 1

  def one(self, sql, args=()):
    with self._reader() as c:
      cur = c.execute(sql, args)
      try:
        return cur.fetchone()
      finally:
        cur.close()

  def all(self, sql, args=()):
    with self._reader() as c:
      return c.execute(sql, args).fetchall()

  def set_trace_callback(self, callback):
    """Trace every statement on every connection, the read pool included (tests, diagnostics); None stops."""
    with self._pool_lock:
      self._trace = callback
      conns = [self._write_conn, *self._read_all]
    for c in conns:
      c.set_trace_callback(callback)

  def read_pool_size(self):
    """(open, idle) read connections, for tests and diagnostics."""
    with self._pool_lock:
      return len(self._read_all), len(self._read_idle)

  def close(self, drain_timeout=5.0):
    """Close the write connection and the idle readers, waiting up to drain_timeout for leased readers.

    A reader still leased after that stays open for its caller and is closed when it comes back.
    """
    with self._pool_lock:
      self._closed = True
      deadline = time.monotonic() + drain_timeout
      while self._leased > 0 and self._pool_cv.wait(max(0.0, deadline - time.monotonic())):
        pass
      readers, self._read_idle = self._read_idle, []
      self._read_all = [c for c in self._read_all if c not in readers]
    for c in readers:
      try:
        c.close()
      except sqlite3.Error:
        pass
    with self.lock:
      self._write_conn.close()


def loads(text, default=None):
  if not text:
    return default
  try:
    return json.loads(text)
  except ValueError:
    return default


def dumps(value):
  return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
