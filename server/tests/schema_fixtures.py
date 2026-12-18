"""Prepare disposable empty-widget databases for historical rollback tests."""
from contextlib import closing
import sqlite3


def as_v48(path):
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
