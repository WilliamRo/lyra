# =============================================================================
# db.py: Single-connection SQLite (WAL) with a process lock and migrations.
# =============================================================================

from contextlib import contextmanager
from importlib import resources
import json
import os
from pathlib import Path
import sqlite3
import threading


SCHEMA_VERSION = 18


def _schema_sql():
  return resources.files('lyra_server').joinpath('schema.sql').read_text('utf-8')


class Database:
  """Serialize all access through one connection; every call is short."""

  def __init__(self, path):
    self.path = Path(path)
    self.path.parent.mkdir(parents=True, exist_ok=True)
    try:
      os.chmod(self.path.parent, 0o700)
    except OSError:
      pass
    self.lock = threading.RLock()
    self.conn = sqlite3.connect(
      str(self.path), check_same_thread=False, isolation_level=None, timeout=30,
    )
    self.conn.row_factory = sqlite3.Row
    self.conn.execute('PRAGMA journal_mode=WAL')
    self.conn.execute('PRAGMA foreign_keys=ON')
    self.conn.execute('PRAGMA synchronous=NORMAL')
    self.conn.execute('PRAGMA busy_timeout=5000')
    try:
      os.chmod(self.path, 0o600)
    except OSError:
      pass
    try:
      self._migrate()
    except BaseException:
      self.conn.close()
      raise

  # --- schema --------------------------------------------------------------

  def _version(self):
    try:
      row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
      return int(row[0]) if row else 0
    except sqlite3.OperationalError:
      return 0

  def _migrate(self):
    with self.lock:
      v = self._version()
      if v == 0:
        self.conn.executescript('BEGIN;' + _schema_sql() +
                                f"INSERT INTO meta VALUES ('schema_version', '{SCHEMA_VERSION}'); COMMIT;")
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
      if v > SCHEMA_VERSION:
        raise RuntimeError(f'database schema {v} is newer than this server ({SCHEMA_VERSION})')

  # --- access --------------------------------------------------------------

  @contextmanager
  def tx(self):
    """Exclusive write transaction; yields the connection."""
    with self.lock:
      self.conn.execute('BEGIN IMMEDIATE')
      try:
        yield self.conn
      except BaseException:
        self.conn.execute('ROLLBACK')
        raise
      else:
        self.conn.execute('COMMIT')

  def one(self, sql, args=()):
    with self.lock:
      return self.conn.execute(sql, args).fetchone()

  def all(self, sql, args=()):
    with self.lock:
      return self.conn.execute(sql, args).fetchall()

  def close(self):
    with self.lock:
      self.conn.close()


def loads(text, default=None):
  if not text:
    return default
  try:
    return json.loads(text)
  except ValueError:
    return default


def dumps(value):
  return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
