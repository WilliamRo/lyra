#!/usr/bin/env python3
"""Offline v52 to v51 rollback. Stop Lyra and retain a private backup before using --yes.

Settles pending bot-targeted and leased actions, cancels waiting bot wake deliveries, purges
widget_bot_checkpoints, deletes quiet=1 action messages (preserving voters' receipts via
ON DELETE SET NULL), drops v52 bot tables and lease columns, and retains copied non-FK bot
attribution columns on widget_state_audit and widget_chat_messages so attribution survives.
v51 ignores the retained copied bot attribution columns until re-upgrade to v52.
The optional private export excludes token_hash and widget_bot_checkpoints.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import time


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def export_data(c, path):
  queries = (
    ('widget_bot_tokens',
     'SELECT id, token_prefix, widget_message_id, controller_principal_id, issued_by, label, '
     'scope_read_state, scope_write_public, scope_write_private, scope_checkpoint, '
     'scope_consume_actions, scope_widget_chat, scope_wake_agents, scope_escalate_actions, '
     'delivery_mode, expires_at, revoked_at, revoked_reason, last_seen_at, created_at '
     'FROM widget_bot_tokens ORDER BY id'),
    ('widget_bot_wakes', 'SELECT * FROM widget_bot_wakes ORDER BY id'),
    ('widget_bot_events', 'SELECT * FROM widget_bot_events ORDER BY id'),
    ('widget_actions_bot',
     'SELECT id, widget_message_id, action_message_id, actor_principal_id, expected_rev, action, '
     'status, reason, delivery_target, quiet, claimed_by_bot_id, lease_until, attempts, created_at, resolved_at '
     "FROM widget_actions WHERE delivery_target='bot' OR claimed_by_bot_id IS NOT NULL ORDER BY id"),
    ('widget_states_v52',
     'SELECT message_id, quiet_actions, allow_collab_with_bot, last_edited_by_kind, '
     'last_edited_by_bot_token_id, last_edited_by_bot_label FROM widget_states ORDER BY message_id'),
  )
  with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
    out.write('{"schema_version":52,"tables":{')
    for tidx, (name, query) in enumerate(queries):
      if tidx:
        out.write(',')
      out.write(json.dumps(name) + ':[')
      for ridx, row in enumerate(c.execute(query)):
        if ridx:
          out.write(',')
        json.dump(dict(row), out, ensure_ascii=False)
      out.write(']')
    out.write('}}')
    out.flush()
    os.fsync(out.fileno())


def _drop_cols(c, table, cols):
  present = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
  for col in cols:
    if col in present:
      c.execute(f'ALTER TABLE {table} DROP COLUMN {col}')


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  parser.add_argument('--export', type=Path)
  action = parser.add_mutually_exclusive_group()
  action.add_argument('--dry-run', action='store_true')
  action.add_argument('--yes', action='store_true')
  args = parser.parse_args(argv)
  if not args.db.is_file():
    print('Expected a database file', file=sys.stderr)
    return 2
  mode = 'rw' if args.yes else 'ro'
  c = sqlite3.connect(args.db.resolve().as_uri() + '?mode=' + mode, uri=True, isolation_level=None)
  c.row_factory = sqlite3.Row
  c.execute('PRAGMA temp_store=MEMORY')
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if args.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '52' or c.execute('PRAGMA user_version').fetchone()[0] != 52:
      print('Expected schema 52', file=sys.stderr)
      return 2
    check(c)
    pending_bot = c.execute(
      "SELECT count(*) FROM widget_actions WHERE status='pending' "
      "AND (delivery_target='bot' OR claimed_by_bot_id IS NOT NULL)"
    ).fetchone()[0]
    waiting_wakes = c.execute(
      "SELECT count(*) FROM widget_bot_wakes wb JOIN messages m ON m.id=wb.wake_message_id "
      "WHERE m.state IN ('waiting', 'claimed') OR EXISTS ("
      "  SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id AND md.state IN ('waiting', 'claimed')"
      ')'
    ).fetchone()[0]
    quiet_mids = [r[0] for r in c.execute(
      'SELECT DISTINCT action_message_id FROM widget_actions '
      'WHERE quiet=1 AND action_message_id IS NOT NULL'
    ).fetchall()]
    for table in ('widget_bot_tokens', 'widget_bot_checkpoints', 'widget_bot_wakes', 'widget_bot_events'):
      print(f'{table} rows to drop: {c.execute(f"SELECT count(*) FROM {table}").fetchone()[0]}')
    print(f'pending bot actions to reject: {pending_bot}')
    print(f'waiting bot wakes to cancel: {waiting_wakes}')
    print(f'quiet action messages to delete: {len(quiet_mids)}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 51.')
      return 0
    if args.export is not None:
      try:
        export_data(c, args.export)
      except FileExistsError:
        print('Choose a new export file', file=sys.stderr)
        return 2
    now = time.time()
    reason = 'Schema downgraded to v51'
    rows = c.execute(
      "SELECT id, action_message_id FROM widget_actions WHERE status='pending' "
      "AND (delivery_target='bot' OR claimed_by_bot_id IS NOT NULL)"
    ).fetchall()
    for row in rows:
      c.execute(
        "UPDATE widget_actions SET status='rejected', reason=?, resolved_at=?, "
        'claimed_by_bot_id=NULL, lease_until=NULL WHERE id=?',
        (reason, now, row['id']),
      )
      mid = row['action_message_id']
      if mid is not None:
        c.execute(
          "UPDATE message_deliveries SET state='cancelled', state_reason=?, cancelled_at=?, "
          "lease_id=NULL, lease_until=NULL WHERE message_id=? AND state IN ('waiting', 'claimed')",
          (reason, now, mid),
        )
        c.execute(
          "UPDATE messages SET state='cancelled', state_reason=?, cancelled_at=?, "
          "lease_id=NULL, lease_until=NULL WHERE id=? AND state IN ('waiting', 'claimed')",
          (reason, now, mid),
        )
    # Cancel waiting and mid-lease claimed bot wakes before dropping widget_bot_wakes.
    wake_mids = [r[0] for r in c.execute(
      'SELECT wake_message_id FROM widget_bot_wakes WHERE wake_message_id IS NOT NULL'
    ).fetchall()]
    for mid in wake_mids:
      c.execute(
        "UPDATE message_deliveries SET state='cancelled', state_reason=?, cancelled_at=?, "
        "lease_id=NULL, lease_until=NULL WHERE message_id=? AND state IN ('waiting', 'claimed')",
        (reason, now, mid),
      )
      c.execute(
        "UPDATE messages SET state='cancelled', state_reason=?, cancelled_at=?, "
        "lease_id=NULL, lease_until=NULL WHERE id=? AND state IN ('waiting', 'claimed')",
        (reason, now, mid),
      )
    c.execute(
      'UPDATE widget_actions SET claimed_by_bot_id=NULL, lease_until=NULL '
      'WHERE claimed_by_bot_id IS NOT NULL OR lease_until IS NOT NULL'
    )
    # Delete quiet=1 action messages before dropping widget_actions.quiet so voters stay hidden on v51.
    # widget_actions.action_message_id is ON DELETE SET NULL, preserving action rows and receipts.
    for qmid in quiet_mids:
      c.execute('DELETE FROM delivery_progress WHERE message_id=?', (qmid,))
      c.execute('DELETE FROM message_progress WHERE message_id=?', (qmid,))
      c.execute('DELETE FROM delivery_attempts WHERE message_id=?', (qmid,))
      c.execute('DELETE FROM reactions WHERE message_id=?', (qmid,))
      c.execute('DELETE FROM message_attachments WHERE message_id=?', (qmid,))
      c.execute('DELETE FROM agent_steer WHERE message_id=?', (qmid,))
      c.execute(
        'UPDATE messages SET comment_thread_id=NULL '
        'WHERE comment_thread_id IN (SELECT id FROM comment_threads WHERE parent_message_id=?)',
        (qmid,),
      )
      c.execute('DELETE FROM comment_threads WHERE parent_message_id=?', (qmid,))
      c.execute(
        'DELETE FROM task_gantt_corrections '
        'WHERE target_id IN (SELECT id FROM message_deliveries WHERE message_id=?) '
        'OR from_mid=? OR to_mid=? OR evidence_message_id=?',
        (qmid, qmid, qmid, qmid),
      )
      c.execute('DELETE FROM message_deliveries WHERE message_id=?', (qmid,))
      c.execute('UPDATE tasks SET origin_message_id=NULL WHERE origin_message_id=?', (qmid,))
      c.execute('UPDATE task_history SET source_message_id=NULL WHERE source_message_id=?', (qmid,))
      c.execute('UPDATE messages SET reply_to_id=NULL WHERE reply_to_id=?', (qmid,))
      c.execute('UPDATE messages SET widget_message_id=NULL WHERE widget_message_id=?', (qmid,))
      c.execute('DELETE FROM messages WHERE id=?', (qmid,))
    c.execute('DELETE FROM widget_bot_checkpoints')
    c.execute('DROP TABLE IF EXISTS widget_bot_checkpoints')
    c.execute('DROP TABLE IF EXISTS widget_bot_wakes')
    c.execute('DROP TABLE IF EXISTS widget_bot_events')
    c.execute('DROP INDEX IF EXISTS ix_widget_actions_bot_pending')
    c.execute('DROP INDEX IF EXISTS uq_widget_bot_active')
    c.execute('DROP INDEX IF EXISTS ix_widget_bot_tokens_widget')
    _drop_cols(c, 'widget_actions', ('claimed_by_bot_id', 'lease_until', 'attempts', 'delivery_target', 'quiet'))
    c.execute('DROP TABLE IF EXISTS widget_bot_tokens')
    _drop_cols(c, 'widget_states', (
      'quiet_actions', 'allow_collab_with_bot', 'last_edited_by_kind',
      'last_edited_by_bot_token_id', 'last_edited_by_bot_label',
    ))
    c.execute("UPDATE meta SET value='51' WHERE key='schema_version'")
    c.execute('PRAGMA user_version=51')
    check(c)
    c.commit()
    return 0
  except (sqlite3.Error, OSError, RuntimeError) as exc:
    print(f'Downgrade aborted: {exc}', file=sys.stderr)
    return 2
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
