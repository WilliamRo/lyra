"""Task #339. Exercise real scoped reads, task edits and offline recovery on disposable databases."""

import json
from pathlib import Path
import sqlite3
import sys
from contextlib import closing

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent, TESTS.parents[1] / 'scripts'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from schema_fixtures import as_v47
import downgrade_v47
import test_server as ts
from lyra_server import mcp_tools
from lyra_server.db import Database
from lyra_server.events import ApiError
from lyra_server.projects import TASK_STATES


CARD = '```lyra-questions\n' + json.dumps({'title': 'Pick', 'questions': [{'label': 'Which split?'}]}) + '\n```'


class ThreadTests(ts.ServerCase):
  auth, admin = ts.GuestAccountTests.auth, ts.GuestAccountTests.admin
  invite, signup = ts.GuestAccountTests.invite, ts.GuestAccountTests.signup

  def setUp(self):
    ts.GuestAccountTests.setUp(self)
    self.o = self.owner()
    cls = type(self)
    if not hasattr(cls, 'pm'):
      cls.pm, cls.worker, cls.other = [self.agent(self.o, 'thread-' + n) for n in ('pm', 'worker', 'other')]
    self.pid = self.api(self.o, 'POST', 'projects', {
      'name': self._testMethodName, 'pm_principal_id': self.pm.pid,
      'member_ids': [self.worker.pid, self.pm.pid]})['project']['id']

  def create(self, **changes):
    return self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Discuss', 'assignee_ids': [self.worker.pid], **changes})['task']

  def patch(self, task, client=None, **changes):
    return self.api(client or self.o, 'PATCH', 'tasks/' + str(task['id']),
                    {'expected_version': task['version'], **changes})['task']

  def test_legacy_status_matrix_conversion_defaults_and_stale_edits(self):
    for status in TASK_STATES:
      with self.subTest(status=status):
        original = self.create(status=status, priority=-2, active_worker_id=self.worker.pid)
        self.assertEqual(original['kind'], 'task')
        path = 'tasks/' + str(original['id'])
        self.api(self.o, 'PATCH', path, {'kind': 'thread'}, 422)
        self.api(self.o, 'PATCH', path, {'kind': 'thread', 'expected_version': True}, 422)
        self.api(self.other, 'PATCH', path, {'kind': 'thread', 'expected_version': 1}, 403)
        thread = self.patch(original, self.worker, kind='thread')
        self.assertEqual(thread['status'], 'closed' if status in ('done', 'cancelled') else 'open')
        self.assertIsNone(thread['priority'])
        self.assertIsNone(thread['active_worker'])
        self.assertIsNone(thread['completed_at'])
        self.assertNotIn('restore_preview', thread)
        self.assertIn('Converted Task to Thread', thread['current_work']['summary'])
        self.api(self.o, 'PATCH', path, {'kind': 'task', 'expected_version': original['version']}, 409)
        renamed = self.patch(thread, title='Continuing')
        self.assertEqual((renamed['kind'], renamed['status']), ('thread', thread['status']))
        restored = self.patch(renamed, kind='task')
        for key in ('id', 'conversation_id', 'assignees', 'leader', 'started_at', 'completed_at', 'priority', 'status'):
          self.assertEqual(restored[key], original[key], key)
        self.assertEqual(restored['title'], 'Continuing')
        self.assertIsNone(restored['active_worker'])
        self.assertIn('Converted Thread to Task', restored['current_work']['summary'])
        self.assertIsNone(self.app.db.one('SELECT 1 FROM task_restore_settings WHERE task_id=?', (original['id'],)))
    project = self.api(self.o, 'GET', f'projects/{self.pid}')['project']
    self.assertEqual(project['task_counts'], dict.fromkeys(TASK_STATES, 1) | {'total': 7})

  def test_direct_thread_and_rejected_alternate_writes(self):
    path = f'projects/{self.pid}/tasks'
    body = {'title': 'Forum', 'assignee_ids': [self.worker.pid], 'kind': 'thread'}
    self.api(self.worker, 'POST', path, body, 403)
    for bad in ({'kind': 'other'}, {'kind': None}, {'kind': 'task', 'status': 'closed'}, {'status': 'planning'}):
      self.api(self.o, 'POST', path, {**body, **bad}, 422)
    thread = self.api(self.pm, 'POST', path, body)['task']
    self.assertEqual((thread['kind'], thread['status'], thread['priority']), ('thread', 'open', None))
    path = 'tasks/' + str(thread['id'])
    self.assertIsNone(self.api(self.o, 'GET', path)['task']['restore_preview'])
    for bad in ({'priority': None}, {'status': 'done'}, {'reason': 'issue'}, {'blocked_reason': ''},
                {'watchdog_enabled': False}, {'watchdog_idle_sec': 900}, {'active_worker_id': self.worker.pid},
                {'restore_preview': {}}, {'snapshot': {}}, {'restore_settings': {}}, {'auto_assign': {}}):
      self.api(self.o, 'PATCH', path, bad, 422)
    self.api(self.worker, 'POST', path + '/history', {'summary': 'handoff', 'handoff_to': self.worker.pid}, 422)
    self.api(self.o, 'POST', path + '/watchdog/dismiss', {}, 409)
    closed = self.patch(thread, self.worker, status='closed', idempotency_key='thread-close')
    self.api(self.o, 'PATCH', path, {'status': 'open', 'idempotency_key': 'thread-close'}, 409)
    self.assertEqual(self.api(self.o, 'GET', path)['task']['status'], 'closed')
    reopened = self.patch(closed, status='open')
    self.assertEqual(reopened['current_work']['status'], 'open')
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'watchdog_default': True})
    self.api(self.worker, 'PATCH', path, {'kind': 'task', 'expected_version': reopened['version']}, 403)
    task = self.patch(reopened, kind='task')
    self.assertEqual((task['status'], task['priority'], task['watchdog']['enabled']), ('open', 0, True))

  def test_mcp_reuses_scoped_reads_and_task_write_guards(self):
    t = self.create(status='blocked', blocked_reason='do-not-copy', priority=17)
    thread = self.patch(t, kind='thread')
    args = {'task_id': t['id']}
    worker = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.worker.pid,))
    for tool in (mcp_tools._h_get_task, mcp_tools._h_get_task_timeline):
      result = tool(self.app, worker, args)[2]
      self.assertEqual(result['structuredContent']['task']['kind'], 'thread')
      self.assertNotIn('restore_preview', json.dumps(result))
      self.assertNotIn('do-not-copy', json.dumps(result))
    edit = {**args, 'expected_version': thread['version']}
    for bad in ({'active_worker_id': worker['id']}, {'status': 'cancelled'}, {'blocked_reason': 'bad'}):
      with self.assertRaises(ApiError):
        mcp_tools._h_update_task(self.app, worker, {**edit, **bad})
    with self.assertRaises(ApiError):
      mcp_tools._h_add_task_event(self.app, worker, {**args, 'summary': 'Assign', 'handoff_to': worker['id']})
    result = mcp_tools._h_update_task(self.app, worker, {**edit, 'status': 'closed'})[2]
    closed = result['structuredContent']['task']
    self.assertEqual((closed['kind'], closed['status'], closed['active_worker']), ('thread', 'closed', None))

  def test_reminder_rights_both_directions_and_new_clock(self):
    self.settings.watchdog_tick_sec = 0
    for enabled in (False, True):
      t = self.create(status='in_progress', watchdog_enabled=enabled, watchdog_idle_sec=600,
                      active_worker_id=self.worker.pid)
      tid = t['id']
      with self.app.db.tx() as c:
        c.execute('UPDATE tasks SET watchdog_nudges=2,watchdog_tripped_at=1,watchdog_last_nudge_at=1,'
                  'watchdog_dismissed_at=2 WHERE id=?', (tid,))
      path = f'tasks/{tid}'
      self.api(self.worker, 'PATCH', path, {'kind': 'thread', 'expected_version': 1}, 403)
      thread = self.patch(t, self.pm, kind='thread')
      self.assertNotIn('watchdog', thread)
      self.clock.advance(3600)
      self.app.sweep_watchdog()
      self.api(self.worker, 'PATCH', path, {'kind': 'task', 'expected_version': thread['version']}, 403)
      restored = self.patch(thread, self.pm, kind='task')
      wd = restored['watchdog']
      self.assertEqual((wd['enabled'], wd['idle_sec'], wd['nudges'], wd['needs_you']), (enabled, 600, 0, False))
      self.assertTrue(all(wd[k] is None for k in ('last_nudge_at', 'tripped_at', 'dismissed_at')))
      self.assertIsNone(restored['active_worker'])
      self.clock.advance(599)
      self.app.sweep_watchdog()
      self.assertEqual(self.api(self.o, 'GET', path)['task']['watchdog']['nudges'], 0)
      self.clock.advance(2)
      self.app.sweep_watchdog()
      self.assertEqual(self.api(self.o, 'GET', path)['task']['watchdog']['nudges'], int(enabled))

  def test_owner_preview_scoped_views_guest_grant_and_history_redaction(self):
    secret = 'previous-blocker-339'
    task = self.create(priority=7, watchdog_enabled=True, watchdog_idle_sec=1800)
    task = self.patch(task, status='blocked', blocked_reason=secret)
    tid = task['id']
    path = f'tasks/{tid}'
    guest = ts.Client(self.base)
    self.assertEqual(self.signup(guest, self.invite(self.o, task_ids=[tid]), 'thread-reader')[0], 200)
    self.create()
    # Prime the guest cache at the same timestamp. An internal conversion adds no visible history ID.
    self.api(guest, 'GET', path + '/timeline')
    thread = self.patch(task, kind='thread', visibility='internal')
    preview = {'status': 'blocked', 'priority': 7, 'blocked_reason': secret,
               'watchdog_enabled': True, 'watchdog_idle_sec': 1800}
    self.assertEqual(self.api(self.o, 'GET', path)['task']['restore_preview'], preview)
    self.api(guest, 'PATCH', path, {'status': 'closed'}, 403)
    self.api(self.pm, 'GET', path, expected=401)
    for client in (guest, self.o, self.worker, self.pm):
      views = [self.api(client, 'GET', path + suffix) for suffix in ('/history', '/timeline')]
      self.assertEqual(views[1]['task']['kind'], 'thread')
      self.assertIsNone(views[1]['task']['priority'])
      views.append(next(p for p in self.api(client, 'GET', 'projects')['projects'] if p['id'] == self.pid))
      if client in (guest, self.o):
        compact = self.api(client, 'GET', 'board?compact=1')
        views.append(next(p for p in compact['projects'] if p['id'] == self.pid))
      for project in views[2:]:
        item = next(t for t in project['tasks'] if t['id'] == tid)
        self.assertEqual((item['kind'], item['priority'], item['blocked_reason']), ('thread', None, None))
        self.assertNotIn('watchdog', item)
        self.assertEqual(project['task_counts']['total'], 0 if client is guest else 1)
        self.assertEqual(project['task_counts']['open'], project['task_counts']['total'])
      if client is guest:
        views.append(self.api(guest, 'GET', path))
      for hidden in (secret, 'restore_preview', 'watchdog_idle_sec', 'task_restore_settings'):
        self.assertNotIn(hidden, json.dumps(views))
    err = self.api(self.worker, 'PATCH', path, {'kind': 'task', 'expected_version': 1}, 409)
    self.assertNotIn(secret, json.dumps(err))
    restored = self.patch(thread, kind='task')
    self.assertEqual((restored['status'], restored['blocked_reason']), ('blocked', secret))
    self.assertNotIn(secret, restored['current_work']['summary'])
    self.assertEqual(self.api(guest, 'GET', path)['task']['conversation_id'], task['conversation_id'])

  def test_closed_thread_keeps_pending_reply_and_unanswered_card(self):
    t = self.create(status='in_progress', active_worker_id=self.worker.pid)
    cid = t['conversation_id']
    path = f'conversations/{cid}/messages'
    msg = self.api(self.o, 'POST', path, {'body': '@thread-worker please check'})['message']
    claim = self.claim(self.worker)
    self.assertEqual(claim['message']['id'], msg['id'])
    card = self.api(self.pm, 'POST', path, {'body': CARD})['message']
    thread = self.patch(t, kind='thread', status='closed')
    self.assertEqual(thread['conversation_id'], cid)
    self.api(self.worker, 'POST', "deliveries/" + claim['lease_id'] + '/delivered')
    self.api(self.worker, 'POST', "messages/" + str(msg['id']) + '/reply', {'body': 'Finished after closing'})
    self.assertIn(card['id'], [q['message_id'] for q in self.api(self.o, 'GET', 'questions/open')['questions']])
    self.assertEqual(self.api(self.o, 'GET', 'tasks/' + str(t['id']))['task']['status'], 'closed')
    chat = self.app.db.one('SELECT kind, task_id FROM conversations WHERE id=?', (cid,))
    self.assertEqual(tuple(chat), ('task', t['id']))

  def test_v46_upgrade_leaves_existing_rows_and_history_intact(self):
    path = Path(self.dir) / 'legacy.sqlite'
    Database(path).close()
    as_v47(path)
    self.assertEqual(downgrade_v47.main([str(path), '--yes']), 0)
    with closing(sqlite3.connect(path)) as c, c:
      c.execute("INSERT INTO projects(id,name,slug,status,created_at,updated_at) VALUES(1,'Legacy','test','active',1,1)")
      for i, status in enumerate(TASK_STATES, 1):
        c.execute('INSERT INTO tasks(id,project_id,title,status,version,priority,created_at,updated_at) '
                  "VALUES(?,1,'Legacy',?,7,12,1,2)", (i, status))
        c.execute("INSERT INTO task_history(task_id,status,kind,summary,created_at) VALUES(?,?,'created','First',1)",
                  (i, status))
      old = c.execute('SELECT * FROM tasks ORDER BY id').fetchall()
      history = c.execute('SELECT * FROM task_history ORDER BY id').fetchall()
    for _ in range(2):
      with closing(Database(path)) as db:
        self.assertEqual(db._version(), 55)
        rows = [tuple(row) for row in db.all('SELECT * FROM tasks ORDER BY id')]
        self.assertEqual(rows, [row + ('task',) for row in old])
        self.assertEqual([tuple(row) for row in db.all('SELECT * FROM task_history ORDER BY id')], history)
        self.assertEqual(db.one('SELECT COUNT(*) FROM task_restore_settings')[0], 0)

  def test_offline_upgrade_restart_and_lossless_rollback(self):
    legacy = self.create(status='in_review', priority=8)
    t = self.create(watchdog_enabled=True)
    t = self.patch(t, status='blocked', blocked_reason='restore this')
    closed = self.patch(t, kind='thread', status='closed')
    direct = self.create(kind='thread')
    path = Path(self.dir) / 'rehearsal.sqlite'
    with closing(sqlite3.connect(path)) as c:
      self.app.db.conn.backup(c)

    def snapshot(c):
      return {name: c.execute('SELECT * FROM ' + name + ' ORDER BY rowid').fetchall()
              for name in ('tasks', 'task_restore_settings', 'task_history', 'conversations',
                           'task_assignees', 'conversation_members', 'guest_tasks', 'messages')}

    with closing(sqlite3.connect(path)) as c:
      before = snapshot(c)
    as_v47(path)
    with closing(sqlite3.connect(path)) as c:
      snapshot_v47 = snapshot(c)
    self.assertEqual(downgrade_v47.main([str(path), '--dry-run']), 0)
    with closing(sqlite3.connect(path)) as c:
      self.assertEqual(snapshot(c), snapshot_v47)
    self.assertEqual(downgrade_v47.main([str(path), '--yes']), 0)
    with closing(sqlite3.connect(path)) as c:
      self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '46')
      self.assertNotIn('kind', [r[1] for r in c.execute('PRAGMA table_info(tasks)')])
      self.assertEqual(c.execute('SELECT status,priority FROM tasks WHERE id=?', (legacy['id'],)).fetchone(),
                       ('in_review', 8))
      self.assertNotIn('restore this', str(c.execute('SELECT summary,detail FROM task_history WHERE task_id=?',
                                                    (closed['id'],)).fetchall()))
      for item, state in ((direct, 'open'), (closed, 'cancelled')):
        self.assertEqual(c.execute('SELECT status,blocked_reason,watchdog_enabled FROM tasks WHERE id=?',
                                   (item['id'],)).fetchone(), (state, None, 0))
      with c:
        c.execute('UPDATE tasks SET version=version+1 WHERE id=?', (direct['id'],))
    with self.assertRaisesRegex(RuntimeError, 'Reconcile'):
      Database(path)
    with closing(sqlite3.connect(path)) as c:
      self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '46')
      with c:
        c.execute('UPDATE tasks SET version=version-1 WHERE id=?', (direct['id'],))
    for _ in range(2):
      with closing(Database(path)) as db:
        self.assertEqual(db._version(), 55)
        self.assertIsNone(db.one('PRAGMA foreign_key_check'))
        self.assertEqual(db.one('PRAGMA integrity_check')[0], 'ok')
      with closing(sqlite3.connect(path)) as c:
        self.assertEqual(snapshot(c), before)
