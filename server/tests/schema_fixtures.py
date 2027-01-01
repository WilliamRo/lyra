"""Prepare disposable empty-widget databases for historical rollback tests."""
from contextlib import closing
import sqlite3


SCHEMA_V75 = 75
SCHEMA_V76 = 76
SCHEMA_V77 = 77
SCHEMA_V78 = 78
SCHEMA_V79 = 79
SCHEMA_V80 = 80


def as_v79(path):
  from pathlib import Path
  import importlib.util
  spec = importlib.util.spec_from_file_location('downgrade_v79', Path(__file__).resolve().parents[2] / 'scripts' / 'downgrade_v79.py')
  tool = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(tool)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(SCHEMA_V80):
      raise AssertionError(f'fixture must be schema {SCHEMA_V80}')
    c.execute('BEGIN')
    if any(tool.counts(c).values()):
      raise AssertionError('unexpected v80 Calendar data')
    tool.revert(c)


def as_v78(path):
  as_v79(path)
  from pathlib import Path
  import importlib.util
  spec = importlib.util.spec_from_file_location('downgrade_v78', Path(__file__).resolve().parents[2] / 'scripts' / 'downgrade_v78.py')
  tool = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(tool)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(SCHEMA_V79):
      raise AssertionError(f'fixture must be schema {SCHEMA_V79}')
    c.execute('BEGIN')
    if any(tool.counts(c).values()):
      raise AssertionError('unexpected v79 lease data')
    tool.revert(c)


def as_v77(path):
  as_v78(path)
  from pathlib import Path
  import importlib.util
  spec = importlib.util.spec_from_file_location('downgrade_v77', Path(__file__).resolve().parents[2] / 'scripts' / 'downgrade_v77.py')
  tool = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(tool)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(SCHEMA_V78):
      raise AssertionError(f'fixture must be schema {SCHEMA_V78}')
    c.execute('BEGIN')
    if c.execute('SELECT 1 FROM widget_shares UNION ALL SELECT 1 FROM widget_share_media LIMIT 1').fetchone():
      raise AssertionError('unexpected v78 widget share data')
    tool.revert(c)


def as_v76(path):
  as_v77(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(SCHEMA_V77):
      raise AssertionError(f'fixture must be schema {SCHEMA_V77}')
    c.execute('BEGIN')
    if c.execute('SELECT 1 FROM screen_access_eligibility UNION ALL SELECT 1 FROM screen_access_audit LIMIT 1').fetchone():
      raise AssertionError('unexpected v77 access data')
    c.execute('DROP TRIGGER screen_access_role')
    c.execute('DROP TABLE screen_access_audit')
    c.execute('DROP TABLE screen_access_eligibility')
    c.execute("UPDATE meta SET value='76' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=76')


def as_v75(path):
  as_v76(path)
  from pathlib import Path
  import importlib.util
  spec = importlib.util.spec_from_file_location('downgrade_v75', Path(__file__).resolve().parents[2] / 'scripts' / 'downgrade_v75.py')
  tool = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(tool)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(SCHEMA_V76):
      raise AssertionError(f'fixture must be schema {SCHEMA_V76}')
    c.execute('BEGIN')
    tool.revert(c)


def as_v74(path):
  as_v75(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(SCHEMA_V75):
      raise AssertionError(f'fixture must be schema {SCHEMA_V75}')
    c.execute('BEGIN')
    if c.execute('SELECT 1 FROM screen_drafts UNION ALL SELECT 1 FROM screen_draft_audit LIMIT 1').fetchone():
      raise AssertionError('unexpected v75 draft data')
    c.execute('DROP TABLE screen_draft_audit')
    c.execute('DROP TABLE screen_drafts')
    c.execute("UPDATE meta SET value='74' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=74')


def as_v73(path):
  with closing(sqlite3.connect(path)) as c:
    if c.execute("SELECT 1 FROM calendar_entries UNION ALL SELECT 1 FROM calendar_entry_history "
                 "UNION ALL SELECT 1 FROM meta WHERE key='atrium_native_calendar' LIMIT 1").fetchone():
      raise AssertionError('unexpected calendar data')
  as_v74(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '74':
      raise AssertionError('fixture must be schema 74')
    c.execute('BEGIN')
    if c.execute("SELECT 1 FROM calendar_entries UNION ALL SELECT 1 FROM calendar_entry_history "
                 "UNION ALL SELECT 1 FROM meta WHERE key='atrium_native_calendar' LIMIT 1").fetchone():
      raise AssertionError('unexpected v74 calendar data')
    c.execute('DROP TABLE calendar_entry_history')
    c.execute('DROP TABLE calendar_entries')
    c.execute("UPDATE meta SET value='73' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=73')


def as_v72(path):
  as_v73(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '73':
      raise AssertionError('fixture must be schema 73')
    if c.execute('SELECT 1 FROM agent_wakeup_schedules LIMIT 1').fetchone():
      raise AssertionError('unexpected v73 schedules')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER agent_wakeup_schedule_outcome')
    c.execute('DROP INDEX ix_agent_wakeups_schedule_recent')
    c.execute('DROP INDEX uq_agent_wakeups_schedule_slot')
    c.execute('DROP TABLE agent_wakeup_schedule_audit')
    c.execute('ALTER TABLE agent_wakeups DROP COLUMN scheduled_for')
    c.execute('ALTER TABLE agent_wakeups DROP COLUMN schedule_id')
    c.execute('DROP TABLE agent_wakeup_schedules')
    c.execute("UPDATE meta SET value='72' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=72')


def as_v71(path):
  as_v72(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '72':
      raise AssertionError('fixture must be schema 72')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER widget_code_history_unlink')
    c.execute('DROP TABLE widget_code_revisions')
    c.execute("UPDATE meta SET value='71' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=71')


def as_v70(path):
  as_v71(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '71':
      raise AssertionError('fixture must be schema 71')
    if c.execute('SELECT 1 FROM external_store UNION ALL SELECT 1 FROM remote_files UNION ALL SELECT 1 FROM store_deletes LIMIT 1').fetchone():
      raise AssertionError('unexpected v71 external store rows')
    c.execute('BEGIN')
    c.execute('DROP INDEX IF EXISTS ix_remote_files_state')
    c.execute('DROP TABLE store_deletes')
    c.execute('DROP TABLE remote_files')
    c.execute('DROP TABLE external_store')
    c.execute("UPDATE meta SET value='70' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=70')


def as_v69(path):
  as_v70(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '70':
      raise AssertionError('fixture must be schema 70')
    if c.execute("SELECT 1 FROM agent_wakeups WHERE state='armed' LIMIT 1").fetchone():
      raise AssertionError('unexpected v70 open agent wakeup')
    c.execute('BEGIN')
    c.execute('DROP TABLE agent_wakeup_audit')
    c.execute('DROP TABLE agent_wakeups')
    c.execute("UPDATE meta SET value='69' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=69')


def as_v68(path):
  as_v69(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '69':
      raise AssertionError('fixture must be schema 69')
    if c.execute('SELECT 1 FROM guest_atrium_items LIMIT 1').fetchone():
      raise AssertionError('unexpected v69 guest atrium pin')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER IF EXISTS tr_guest_atrium_msg_cancelled')
    c.execute('DROP TRIGGER IF EXISTS tr_guest_atrium_item_cascade_rev')
    c.execute('DROP TABLE guest_atrium_items')
    c.execute('DROP TABLE guest_atrium_state')
    c.execute("UPDATE meta SET value='68' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=68')


def as_v67(path):
  as_v68(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '68':
      raise AssertionError('fixture must be schema 68')
    if c.execute('SELECT 1 FROM atrium_bar LIMIT 1').fetchone():
      raise AssertionError('unexpected v68 header bar line')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER tr_atrium_bar_msg_cancelled')
    c.execute('DROP TABLE atrium_bar')
    c.execute("DELETE FROM meta WHERE key='atrium_bar_rev'")
    c.execute("UPDATE meta SET value='67' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=67')


def as_v66(path):
  as_v67(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '67':
      raise AssertionError('fixture must be schema 67')
    if c.execute("SELECT 1 FROM attachments WHERE removed_at IS NOT NULL OR storage_relpath LIKE '%.bin' LIMIT 1").fetchone():
      raise AssertionError('unexpected v67 large file')
    c.execute('BEGIN')
    c.execute('DROP TABLE attachment_uploads')
    c.execute('ALTER TABLE attachments DROP COLUMN removed_at')
    c.execute('ALTER TABLE attachments DROP COLUMN removed_by')
    c.execute("UPDATE meta SET value='66' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=66')


def as_v65(path):
  as_v66(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '66':
      raise AssertionError('fixture must be schema 66')
    if c.execute('SELECT 1 FROM widget_states WHERE quick_listed LIMIT 1').fetchone():
      raise AssertionError('unexpected v66 list choice')
    c.execute('BEGIN')
    c.execute('ALTER TABLE widget_states DROP COLUMN quick_listed')
    c.execute("UPDATE meta SET value='65' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=65')


def as_v64(path):
  as_v65(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '65':
      raise AssertionError('fixture must be schema 65')
    if c.execute('SELECT 1 FROM widget_records UNION ALL SELECT 1 FROM idle_visits LIMIT 1').fetchone():
      raise AssertionError('unexpected v65 records')
    c.execute('BEGIN')
    for name in ('widget_reactions', 'widget_record_reads', 'widget_record_log', 'widget_records', 'widget_record_heads',
                 'idle_visits', 'idle_policy'):
      c.execute(f'DROP TABLE {name}')
    c.execute("UPDATE meta SET value='64' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=64')


def as_v63(path):
  as_v64(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '64':
      raise AssertionError('fixture must be schema 64')
    if c.execute('SELECT 1 FROM widget_code_audit LIMIT 1').fetchone():
      raise AssertionError('unexpected v64 shared widget code')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER widget_code_msg_cancelled')
    c.execute('DROP TABLE widget_code_audit')
    c.execute('DROP TABLE widget_code_links')
    c.execute('DROP TABLE widget_code_groups')
    c.execute("UPDATE meta SET value='63' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=63')


def as_v62(path):
  as_v63(path)
  with closing(sqlite3.connect(path, isolation_level=None)) as c:
    c.execute('PRAGMA temp_store=MEMORY')
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '63':
      raise AssertionError('fixture must be schema 63')
    if c.execute("SELECT 1 FROM comment_threads WHERE anchor_kind='widget' OR anchor_section IS NOT NULL LIMIT 1").fetchone():
      raise AssertionError('unexpected v63 widget comment')
    c.execute('PRAGMA foreign_keys=OFF')
    try:
      c.execute('BEGIN')
      c.execute(
        'CREATE TABLE comment_threads_v62 ('
        'id INTEGER PRIMARY KEY,'
        'conversation_id INTEGER NOT NULL REFERENCES conversations(id),'
        'parent_message_id INTEGER NOT NULL REFERENCES messages(id),'
        'quote_text TEXT NOT NULL,'
        "anchor_kind TEXT NOT NULL DEFAULT 'body' CHECK (anchor_kind IN ('body', 'question_card')),"
        'created_by INTEGER NOT NULL REFERENCES principals(id),'
        'default_target_id INTEGER REFERENCES principals(id),'
        'dismissed_at REAL,'
        'dismissed_by INTEGER REFERENCES principals(id),'
        'created_at REAL NOT NULL,'
        'updated_at REAL NOT NULL,'
        "highlight_color TEXT NOT NULL DEFAULT 'amber' CHECK (highlight_color IN ('amber','peach','rose','lilac','sky','mint')),"
        'quote_prefix TEXT CHECK (length(quote_prefix)<=32),'
        'quote_suffix TEXT CHECK (length(quote_suffix)<=32),'
        'quote_occurrence INTEGER CHECK (quote_occurrence>=0),'
        'parent_body_sha TEXT)'
      )
      cols = (
        'id, conversation_id, parent_message_id, quote_text, anchor_kind, '
        'created_by, default_target_id, dismissed_at, dismissed_by, created_at, updated_at, '
        'highlight_color, quote_prefix, quote_suffix, quote_occurrence, parent_body_sha'
      )
      c.execute(f'INSERT INTO comment_threads_v62({cols}) SELECT {cols} FROM comment_threads')
      c.execute('DROP TABLE comment_threads')
      c.execute('ALTER TABLE comment_threads_v62 RENAME TO comment_threads')
      c.execute('CREATE INDEX IF NOT EXISTS ix_comment_threads_parent ON comment_threads(parent_message_id, id)')
      c.execute('CREATE INDEX IF NOT EXISTS ix_comment_threads_conv ON comment_threads(conversation_id, parent_message_id, id)')
      c.execute("UPDATE meta SET value='62' WHERE key='schema_version'")
      c.execute('PRAGMA user_version=62')
      c.execute('COMMIT')
    finally:
      c.execute('PRAGMA foreign_keys=ON')


def as_v61(path):
  as_v62(path)
  with closing(sqlite3.connect(path)) as c, c:
    c.execute('PRAGMA temp_store=MEMORY')
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '62':
      raise AssertionError('fixture must be schema 62')
    if c.execute('SELECT 1 FROM comment_thread_participants LIMIT 1').fetchone():
      raise AssertionError('unexpected comment grant')
    c.execute('BEGIN')
    c.execute('DROP TABLE comment_thread_participants')
    for col in ('highlight_color', 'quote_prefix', 'quote_suffix', 'quote_occurrence', 'parent_body_sha'):
      c.execute('ALTER TABLE comment_threads DROP COLUMN ' + col)
    c.execute("UPDATE meta SET value='61' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=61')


def as_v60(path):
  as_v61(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '61':
      raise AssertionError('fixture must be schema 61')
    for table in ('widget_edit_leases',):
      if c.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone():
        raise AssertionError(f'fixture must contain no v61 {table} data')
    if c.execute("SELECT 1 FROM widget_collaborators WHERE scope != 'state' LIMIT 1").fetchone():
      raise AssertionError('fixture must contain no v61 code-scoped collaborator data')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER IF EXISTS widget_lifecycle_audit_immutable')
    c.execute('DROP INDEX IF EXISTS ix_widget_lifecycle_audit_msg')
    c.execute('DROP INDEX IF EXISTS ix_widget_edit_leases_expires')
    c.execute('DROP TABLE IF EXISTS widget_lifecycle_audit')
    c.execute('DROP TABLE IF EXISTS widget_edit_leases')
    c.execute(
      'CREATE TABLE widget_collaborators_v60 ('
      'id INTEGER PRIMARY KEY,'
      'message_id INTEGER NOT NULL REFERENCES widget_states(message_id) ON DELETE CASCADE,'
      'principal_id INTEGER REFERENCES principals(id) ON DELETE CASCADE,'
      "effect TEXT NOT NULL CHECK (effect IN ('allow','deny')),"
      'granted_by INTEGER NOT NULL REFERENCES principals(id),'
      'granted_at REAL NOT NULL)'
    )
    c.execute(
      'INSERT INTO widget_collaborators_v60(id,message_id,principal_id,effect,granted_by,granted_at) '
      'SELECT id,message_id,principal_id,effect,granted_by,granted_at FROM widget_collaborators'
    )
    c.execute('DROP TABLE widget_collaborators')
    c.execute('ALTER TABLE widget_collaborators_v60 RENAME TO widget_collaborators')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_person '
              'ON widget_collaborators(message_id, principal_id) WHERE principal_id IS NOT NULL')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS ix_widget_collaborator_everyone '
              'ON widget_collaborators(message_id) WHERE principal_id IS NULL')
    c.execute('UPDATE widget_states SET ended_reason=NULL, ended_by_principal_id=NULL')
    c.execute('ALTER TABLE widget_states DROP COLUMN ended_reason')
    c.execute('ALTER TABLE widget_states DROP COLUMN ended_by_principal_id')
    c.execute("UPDATE meta SET value='60' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=60')


def as_v59(path):
  as_v60(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '60':
      raise AssertionError('fixture must be schema 60')
    if c.execute('SELECT 1 FROM atrium_remote_items LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no v60 atrium_remote_items data')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER IF EXISTS atrium_item_cascade_local_rev')
    c.execute('DROP TRIGGER IF EXISTS atrium_remote_item_cascade_audit')
    c.execute('DROP INDEX IF EXISTS ix_atrium_remote_items_container')
    c.execute('DROP INDEX IF EXISTS ix_atrium_remote_items_org')
    c.execute('DROP TABLE IF EXISTS atrium_remote_items')
    c.execute("DELETE FROM meta WHERE key='atrium_local_rev'")
    c.execute("UPDATE meta SET value='59' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=59')


def as_v58(path):
  as_v59(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '59':
      raise AssertionError('fixture must be schema 59')
    if c.execute('SELECT 1 FROM message_compact_meta LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no v59 message_compact_meta data')
    c.execute('BEGIN')
    c.execute('DROP INDEX IF EXISTS ix_msg_compact_run')
    c.execute('DROP INDEX IF EXISTS ix_msg_compact_conv_quiet')
    c.execute('DROP TABLE IF EXISTS message_compact_meta')
    c.execute("UPDATE meta SET value='58' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=58')


def as_v57(path):
  as_v58(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '58':
      raise AssertionError('fixture must be schema 58')
    if any(c.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
           for table in ('atrium_custom_icons', 'atrium_icon_audit')):
      raise AssertionError('fixture must contain no v58 atrium custom icon data')
    if c.execute("SELECT 1 FROM atrium_items WHERE icon_ref LIKE 'sha256:%' LIMIT 1").fetchone():
      raise AssertionError('fixture must contain no v58 sha256 icon_ref data')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER IF EXISTS atrium_icon_audit_append_only')
    c.execute('DROP INDEX IF EXISTS ix_atrium_icon_audit_rev')
    c.execute('DROP TABLE IF EXISTS atrium_icon_audit')
    c.execute('DROP INDEX IF EXISTS ix_atrium_custom_icons_uploader')
    c.execute('DROP INDEX IF EXISTS ix_atrium_custom_icons_created')
    c.execute('DROP TABLE IF EXISTS atrium_custom_icons')
    c.execute("DELETE FROM meta WHERE key='atrium_icons_rev'")
    c.execute("UPDATE meta SET value='57' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=57')


def as_v56(path):
  as_v57(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '57':
      raise AssertionError('fixture must be schema 57')
    if c.execute('SELECT 1 FROM widget_names LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no v57 widget_names data')
    c.execute('BEGIN')
    c.execute('DROP TRIGGER IF EXISTS tr_widget_names_msg_cancelled')
    c.execute('DROP INDEX IF EXISTS ix_messages_conv_widget')
    c.execute('DROP INDEX IF EXISTS ix_widget_names_conv')
    c.execute('DROP INDEX IF EXISTS uq_widget_names_norm')
    c.execute('DROP TABLE IF EXISTS widget_names')
    c.execute("UPDATE meta SET value='56' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=56')


def as_v55(path):
  as_v56(path)
  with closing(sqlite3.connect(path)) as c, c:
    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '56':
      raise AssertionError('fixture must be schema 56')
    if c.execute('SELECT 1 FROM widget_attachments LIMIT 1').fetchone():
      raise AssertionError('fixture must contain no v56 widget_attachments data')
    c.execute('BEGIN')
    c.execute('DROP INDEX IF EXISTS ix_widget_attachments_att')
    c.execute('DROP INDEX IF EXISTS ix_widget_attachments_order')
    c.execute('DROP TABLE IF EXISTS widget_attachments')
    c.execute("UPDATE meta SET value='55' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=55')


def as_v54(path):
  as_v55(path)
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
