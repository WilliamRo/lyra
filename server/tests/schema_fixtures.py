"""Prepare disposable empty-widget databases for historical rollback tests."""
from contextlib import closing
import sqlite3


def as_v54(path):
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '55':
      raise AssertionError('fixture must be schema 55')
    if any(c.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
           for table in ('atrium_folders', 'atrium_items', 'atrium_audit')):
      raise AssertionError('fixture must contain no v55 atrium data')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER IF EXISTS atrium_item_cascade_audit')
    c.execute('DROP TRIGGER IF EXISTS atrium_audit_append_only')
    c.execute('DROP TABLE IF EXISTS atrium_audit')
    c.execute('DROP TABLE IF EXISTS atrium_items')
    c.execute('DROP TABLE IF EXISTS atrium_folders')
    c.execute("DELETE FROM meta WHERE key='atrium_rev'")
    c.execute("UPDATE meta SET value='54' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=54')


def as_v53(path):
  as_v54(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '54':
      raise AssertionError('fixture must be schema 54')
    if c.execute('SELECT 1 FROM widget_audio_assets LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no v54 widget_audio_assets data')
    c.execute('BEGIN')
    c.execute('DROP TABLE IF EXISTS widget_audio_assets')
    c.execute('DROP INDEX IF EXISTS ix_widget_audio_assets_widget')
    c.execute('ALTER TABLE widget_bot_tokens DROP COLUMN scope_audio_source')
    c.execute('ALTER TABLE widget_states DROP COLUMN allow_guest_audio')
    c.execute("UPDATE meta SET value='53' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=53')


def as_v52(path):
  as_v53(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '53':
      raise AssertionError('fixture must be schema 53')
    if c.execute('SELECT 1 FROM connector_host_config LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no v53 connector_host_config data')
    c.execute('BEGIN')
    c.execute('DROP TABLE IF EXISTS connector_host_config')
    c.execute("UPDATE meta SET value='52' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=52')


def as_v51(path):
  as_v52(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '52':
      raise AssertionError('fixture must be schema 52')
    if any(c.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
           for table in ('widget_bot_tokens', 'widget_bot_checkpoints', 'widget_bot_wakes', 'widget_bot_events')):
      raise AssertionError('fixture must contain no v52 widget bot data')
    c.execute('BEGIN')
    c.execute('DROP TABLE IF EXISTS widget_bot_checkpoints')
    c.execute('DROP TABLE IF EXISTS widget_bot_wakes')
    c.execute('DROP TABLE IF EXISTS widget_bot_events')
    c.execute('DROP INDEX IF EXISTS ix_widget_actions_bot_pending')
    c.execute('DROP INDEX IF EXISTS uq_widget_bot_active')
    c.execute('DROP INDEX IF EXISTS ix_widget_bot_tokens_widget')
    for col in ('claimed_by_bot_id', 'lease_until', 'attempts', 'delivery_target', 'quiet'):
      c.execute(f'ALTER TABLE widget_actions DROP COLUMN {col}')
    c.execute('DROP TABLE IF EXISTS widget_bot_tokens')
    for col in ('quiet_actions', 'allow_collab_with_bot', 'last_edited_by_kind',
                'last_edited_by_bot_token_id', 'last_edited_by_bot_label'):
      c.execute(f'ALTER TABLE widget_states DROP COLUMN {col}')
    for col in ('sender_kind', 'bot_token_id', 'bot_label'):
      c.execute(f'ALTER TABLE widget_chat_messages DROP COLUMN {col}')
    for col in ('actor_kind', 'bot_token_id', 'bot_label'):
      c.execute(f'ALTER TABLE widget_state_audit DROP COLUMN {col}')
    c.execute("UPDATE meta SET value='51' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=51')


def as_v50(path):
  as_v51(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '51':
      raise AssertionError('fixture must be schema 51')
    if any(c.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
           for table in ('widget_collaborators', 'widget_state_audit')):
      raise AssertionError('fixture must contain no v51 collaboration data')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER widget_state_audit_immutable')
    c.execute('DROP TABLE widget_state_audit')
    c.execute('DROP TABLE widget_collaborators')
    c.execute('ALTER TABLE widget_states DROP COLUMN last_edited_at')
    c.execute('ALTER TABLE widget_states DROP COLUMN last_edited_by_principal_id')
    c.execute('ALTER TABLE guest_tasks DROP COLUMN edit_widget_state')
    c.execute('ALTER TABLE guest_projects DROP COLUMN edit_widget_state')
    c.execute('ALTER TABLE guest_tokens DROP COLUMN can_edit_widget_state')
    c.execute('ALTER TABLE guest_invites DROP COLUMN can_edit_widget_state')
    c.execute("UPDATE meta SET value='50' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=50')


def as_v49(path):
  as_v50(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '50':
      raise AssertionError('fixture must be schema 50')
    for q in (
        'SELECT 1 FROM guest_project_agents LIMIT 1',
        'SELECT 1 FROM guest_task_agents LIMIT 1',
        "SELECT 1 FROM guest_tasks WHERE grant_mode='inherit_restriction' LIMIT 1",
    ):
      if c.execute(q).fetchone():
        raise AssertionError('fixture must contain no v50 guest matrix data')
    c.executescript("""
      BEGIN;
      DROP TRIGGER IF EXISTS tr_guest_project_cleanup_task_restrictions;
      DROP TABLE IF EXISTS guest_project_agents;
      DROP TABLE IF EXISTS guest_task_agents;
      ALTER TABLE guest_invites DROP COLUMN can_create_live_widget;
      ALTER TABLE guest_tokens DROP COLUMN can_create_live_widget;
      ALTER TABLE guest_projects DROP COLUMN wake;
      ALTER TABLE guest_tasks DROP COLUMN grant_mode;
      ALTER TABLE guest_tasks DROP COLUMN wake;
      ALTER TABLE widget_states DROP COLUMN created_via_token;
      ALTER TABLE widget_states DROP COLUMN author_principal_id;
      ALTER TABLE widget_states DROP COLUMN original_creator_principal_id;
      ALTER TABLE widget_actions DROP COLUMN authority;
      UPDATE meta SET value='49' WHERE key='schema_version';
      COMMIT;
    """)


def as_v48(path):
  as_v49(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '49':
      raise AssertionError('fixture must be schema 49')
    if c.execute('SELECT 1 FROM widget_chat_messages LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no chat')
    c.execute('BEGIN')
    c.execute('DROP TABLE widget_chat_receipts')
    c.execute('DROP TABLE widget_chat_messages')
    c.execute("UPDATE meta SET value='48' WHERE key='schema_version'")


def as_v47(path):
  as_v48(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '48':
      raise AssertionError('fixture must be schema 48')
    if c.execute('SELECT 1 FROM widget_bundles LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no widgets')
    c.executescript("""
      BEGIN;
      DROP TRIGGER widget_member_left;
      DROP TRIGGER widget_revoked;
      DROP TRIGGER widget_token_revoked;
      DROP TABLE widget_actions;
      DROP TABLE widget_private_states;
      DROP TABLE widget_states;
      DROP TABLE widget_uploads;
      DROP TABLE widget_bundles;
      ALTER TABLE messages DROP COLUMN widget_message_id;
      ALTER TABLE messages DROP COLUMN message_kind;
      UPDATE meta SET value='47' WHERE key='schema_version';
      COMMIT;
    """)
