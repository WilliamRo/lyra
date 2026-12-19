#!/usr/bin/env python3
"""Offline v50 to v49 rollback. Stop Lyra first and keep the backup and v50 export private.

Narrowed Guests fail closed (can_message_agents = 0) rather than widening agent wakeup,
inherited task restriction rows are removed, and open Guest live widgets are ended.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import time


_NARROWED_INVITE_WHERE = """
  EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.wake != 'all')
  OR EXISTS (
    SELECT 1 FROM guest_tasks gt
    WHERE gt.invite_id=i.id AND (gt.wake != 'inherit' OR gt.grant_mode = 'inherit_restriction')
  )
  OR EXISTS (
    SELECT 1 FROM guest_tasks gt
    JOIN tasks t ON t.id = gt.task_id
    WHERE gt.invite_id=i.id AND gt.wake='inherit' AND gt.grant_mode='direct'
      AND NOT EXISTS (
        SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=t.project_id
      )
  )
"""


def check(c):
  if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
    raise RuntimeError('database integrity check failed')


def export_data(c, path):
  queries = (
    ('guest_invites', 'SELECT id, guest_id, label, can_message_agents, can_create_live_widget FROM guest_invites ORDER BY id'),
    ('guest_tokens', 'SELECT principal_id, ceiling, enabled, can_create_live_widget FROM guest_tokens ORDER BY principal_id'),
    ('guest_projects', 'SELECT invite_id, project_id, wake FROM guest_projects ORDER BY invite_id, project_id'),
    ('guest_tasks', 'SELECT invite_id, task_id, wake, grant_mode FROM guest_tasks ORDER BY invite_id, task_id'),
    ('guest_project_agents', 'SELECT invite_id, project_id, agent_id FROM guest_project_agents ORDER BY invite_id, project_id, agent_id'),
    ('guest_task_agents', 'SELECT invite_id, task_id, agent_id FROM guest_task_agents ORDER BY invite_id, task_id, agent_id'),
    ('widget_states',
     'SELECT message_id, mode, ended, original_creator_principal_id, author_principal_id, created_via_token '
     'FROM widget_states ORDER BY message_id'),
    ('widget_actions', 'SELECT id, widget_message_id, actor_principal_id, status, authority FROM widget_actions ORDER BY id'),
  )
  with open(path, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
    out.write('{"schema_version":50,"tables":{')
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


def _end_open_guest_live_widgets(c, now):
  rows = c.execute(
    'SELECT w.message_id FROM widget_states w '
    'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
    'LEFT JOIN principals au ON au.id = w.author_principal_id '
    "WHERE w.mode='live' AND w.ended=0 AND (oc.kind='guest' OR au.kind='guest') "
    'ORDER BY w.message_id'
  ).fetchall()
  for row in rows:
    mid = row['message_id']
    c.execute('DELETE FROM widget_private_states WHERE message_id=?', (mid,))
    pending = c.execute(
      "SELECT id, action_message_id FROM widget_actions WHERE widget_message_id=? AND status='pending'",
      (mid,),
    ).fetchall()
    for act in pending:
      c.execute(
        "UPDATE widget_actions SET status='rejected', resolved_at=?, reason='Schema downgrade to v49' WHERE id=?",
        (now, act['id']),
      )
      amid = act['action_message_id']
      if amid is not None:
        c.execute(
          "UPDATE message_deliveries SET state='cancelled', cancelled_at=?, lease_id=NULL, lease_until=NULL "
          "WHERE message_id=? AND state='waiting'",
          (now, amid),
        )
        c.execute(
          "UPDATE messages SET state='cancelled', state_reason='Schema downgrade to v49' "
          "WHERE id=? AND state='waiting'",
          (amid,),
        )
    c.execute(
      'DELETE FROM message_deliveries '
      "WHERE message_id=? AND state='waiting' AND lease_id IS NULL",
      (mid,),
    )
    if c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone() is None:
      c.execute("UPDATE messages SET state='delivered', state_reason=NULL, delivered_at=COALESCE(delivered_at, ?) "
                "WHERE id=? AND state='waiting'",
                (now, mid))
    c.execute(
      'UPDATE widget_states SET ended=1, ended_at=?, rev=rev+1, updated_at=? WHERE message_id=?',
      (now, now, mid),
    )
  return len(rows)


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
    if not version or version[0] != '50':
      print('Expected schema 50', file=sys.stderr)
      return 2
    check(c)
    narrowed = c.execute(
      f'SELECT count(*) FROM guest_invites i WHERE i.can_message_agents=1 AND ({_NARROWED_INVITE_WHERE})'
    ).fetchone()[0]
    restrictions = c.execute("SELECT count(*) FROM guest_tasks WHERE grant_mode='inherit_restriction'").fetchone()[0]
    live_guest_widgets = c.execute(
      'SELECT count(*) FROM widget_states w '
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      "WHERE w.mode='live' AND w.ended=0 AND (oc.kind='guest' OR au.kind='guest')"
    ).fetchone()[0]
    proj_agents = c.execute('SELECT count(*) FROM guest_project_agents').fetchone()[0]
    task_agents = c.execute('SELECT count(*) FROM guest_task_agents').fetchone()[0]
    print(f'narrowed invites to fail closed: {narrowed}')
    print(f'open guest live widgets to end: {live_guest_widgets}')
    print(f'inherited task restrictions to remove: {restrictions}')
    print(f'agent matrix rows to drop: project={proj_agents} task={task_agents}')
    if not args.yes:
      print('Dry run. Use --yes to downgrade to schema 49.')
      return 0
    if args.export is not None:
      try:
        export_data(c, args.export)
      except FileExistsError:
        print('Choose a new export file', file=sys.stderr)
        return 2
    now = time.time()
    c.execute(f'UPDATE guest_invites SET can_message_agents=0 WHERE id IN (SELECT i.id FROM guest_invites i WHERE {_NARROWED_INVITE_WHERE})')
    _end_open_guest_live_widgets(c, now)
    c.execute("DELETE FROM guest_tasks WHERE grant_mode='inherit_restriction'")
    c.execute('DROP TRIGGER IF EXISTS tr_guest_project_cleanup_task_restrictions')
    c.execute('DROP TABLE IF EXISTS guest_project_agents')
    c.execute('DROP TABLE IF EXISTS guest_task_agents')
    c.execute('ALTER TABLE guest_invites DROP COLUMN can_create_live_widget')
    c.execute('ALTER TABLE guest_tokens DROP COLUMN can_create_live_widget')
    c.execute('ALTER TABLE guest_projects DROP COLUMN wake')
    c.execute('ALTER TABLE guest_tasks DROP COLUMN grant_mode')
    c.execute('ALTER TABLE guest_tasks DROP COLUMN wake')
    c.execute('ALTER TABLE widget_states DROP COLUMN created_via_token')
    c.execute('ALTER TABLE widget_states DROP COLUMN author_principal_id')
    c.execute('ALTER TABLE widget_states DROP COLUMN original_creator_principal_id')
    c.execute('ALTER TABLE widget_actions DROP COLUMN authority')
    c.execute("UPDATE meta SET value='49' WHERE key='schema_version'")
    check(c)
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
