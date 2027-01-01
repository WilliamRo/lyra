"""Owner browser / real MCP protocol, single-writer races and v77 rollback."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS), str(TESTS.parents[1] / 'scripts')]
import downgrade_v76
from lyra_server import backup, db, screen, screen_access
from schema_fixtures import as_v76, as_v77
from test_task548_drafts import DraftCase, PASSWORD
import test_task536_calendar_storage as storage
import test_task549_screen as limited


class AccessTests(DraftCase):
  tool = limited.ScreenTests.tool
  act = limited.ScreenTests.act

  def command(self, target=None, action=None, **fields):
    if target is not None:
      fields['target'] = target
    future = self.pool.submit(self.tool, action or ('show' if target else 'look'), **fields)
    for _ in range(120):
      key = self.status().get('command_id')
      if key:
        return future, key
      if future.done():
        self.fail(future.result())
      time.sleep(.01)
    self.fail('no command')

  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    self.session = ''
    self.screen = self.app.screen
    self.pool = limited.ThreadPoolExecutor(2)
    self.addCleanup(self.pool.shutdown)
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)
    self.pid = self.author.pid
    self.guard = dict(at='chat', conversation_id=self.cid, idle_ms=2500, composing=False, pointer_down=False)
    self.draft = dict(text='Notes for review', conversation_id=self.cid, rev=7, selection=[0, 0],
                      reply_target_id=None, attachment_names=['summary.pdf'], wake_handles=[])

  def status(self, who=None, tab=limited.TAB):
    code, data = (who or self.own).call('GET', '/api/v1/screen?tab_id=' + tab,
                                       headers={'X-Lyra-Screen-Session': self.session})
    self.assertEqual(code, 200)
    return data

  def test_reload_cannot_recover_grant_from_session_storage(self):
    self.begin()
    self.assertNotIn('session', limited.ScreenTests.status(self))
    self.assertIsNone(self.screen.active)
    self.assertEqual(self.history()[0]['reason'], 'reload')

  def access(self):
    return self.api(self.own, 'GET', 'screen/access')

  def history(self):
    return self.api(self.own, 'GET', 'screen/history')['events']

  def allow(self, grant=True, expected=200):
    return self.act('eligibility', expected, agent_id=self.pid, full_access_allowed=grant)

  def begin(self, arm=True):
    self.allow()
    grant = self.act('start', mode='full', agent_id=self.pid)['session']
    self.session = grant['id']
    self.assertEqual(grant['scope'], 'full')
    self.assertEqual(grant['until'], self.app.now() + 7200)
    self.assertEqual(grant['idle_until'], self.app.now() + 300)
    self.assertIsNone(grant['armed_conversation_id'])
    if arm:
      self.act('share', conversation_id=self.cid)
    return grant

  def read(self, draft=None):
    result, key = self.command(action='composer_read')
    claim = self.act('claim', command_id=key, **self.guard)
    self.assertEqual(claim['target'], dict(conversation_id=self.cid))
    self.act('ack', command_id=key, status='ok', composer=draft or self.draft, **self.guard)
    return result.result(timeout=2)

  def edit(self, post=None):
    rev = self.read()['rev']
    result, key = self.command(action='composer_edit', conversation_id=self.cid, rev=rev,
                               old_text='review', new_text='tomorrow')
    claim = self.act('claim', command_id=key, composer=self.draft, **self.guard)
    self.assertEqual(claim['target'], dict(conversation_id=self.cid, rev=7, old_text='review', new_text='tomorrow'))
    after = dict(self.draft, rev=8, text='Notes for tomorrow')
    receipt = self.act('ack', command_id=key, status='ok', composer=post or after, **self.guard)
    self.assertEqual(result.result(timeout=2)['status'], 'changed' if post else 'ok')
    return receipt

  def test_only_owner_and_explicit_eligible_senator(self):
    self.assertFalse(next(p for p in self.access()['senators'] if p['id'] == self.pid)['full_access_allowed'])
    self.act('start', 403, mode='full', agent_id=self.pid)
    for who in (self.author, self.guest('Visitor')):
      for route in ('access', 'history'):
        self.assertIn(who.call('GET', '/api/v1/screen/' + route)[0], (401, 403))
      self.assertIn(who.call('POST', '/api/v1/screen/eligibility',
                             dict(agent_id=self.pid, full_access_allowed=True))[0], (401, 403))
    self.own.origin = 'https://other.invalid'
    self.allow(True, 403)
    self.own.origin = self.base
    self.allow(1, 422)
    self.allow()
    self.assertEqual(self.tool('ask', mode='full')['error'], 'invalid_params')
    self.assertEqual(self.tool('ask')['status'], 'pending')
    key = self.status()['ask']['id']
    self.act('allow', 422, request_id=key, mode='full')
    self.session = self.act('allow', request_id=key)['session']['id']
    self.assertEqual(self.status()['session']['scope'], 'look_and_show')
    self.act('share', 403, conversation_id=self.cid)
    self.assertEqual(self.tool('composer_read'), {'status': 'unarmed'})
    self.begin()
    self.api(self.own, 'POST', 'senate/consuls', {'principal_id': self.pid})
    self.assertIsNone(self.screen.active)
    self.allow(True, 422)
    self.act('start', 403, mode='full', agent_id=self.pid)
    self.app.dismiss_consul(self.pid)
    self.act('start', 403, mode='full', agent_id=self.pid)

  def test_tab_binding_pause_revocation_and_ownership_loss(self):
    grant = self.begin()
    second = self.owner()
    self.assertNotIn('session', self.status(second))
    self.assertNotIn('session', self.status(tab=limited.OTHER))
    self.act('activity', 409, who=second)
    self.act('share', 409, tab_id=limited.OTHER, conversation_id=self.cid)
    result, key = self.command(action='composer_read')
    self.act('claim', 409, command_id=key, tab_id=limited.OTHER, **self.guard)
    self.act('pause', reason='hidden')
    self.assertEqual(result.result(timeout=2), {'status': 'changed'})
    self.assertEqual(self.tool('look'), {'status': 'paused'})
    self.act('resume')
    self.assertEqual(self.tool('composer_read'), {'status': 'unarmed'})
    self.assertNotIn(grant['id'], json.dumps(self.access()))
    self.act('revoke', 409, who=second, session_ref='stale')
    self.act('revoke', who=second, session_ref=grant['session_ref'])
    self.assertEqual(self.tool('composer_read'), {'status': 'inactive'})
    for cause in ('closed', 'reload', 'ownership_lost'):
      self.begin()
      self.act('stop', reason=cause)
      self.assertIsNone(self.screen.active)
      self.assertEqual(self.history()[0]['reason'], cause)
    self.begin()
    self.allow(False)
    self.assertIsNone(self.screen.active)
    self.act('start', 403, mode='full', agent_id=self.pid)

  def test_fixed_lease_and_real_owner_activity_only(self):
    self.begin()
    self.act('extend', 409)
    self.clock.advance(299)
    self.assertEqual(self.read()['status'], 'ok')
    self.clock.advance(1)
    self.screen.tick()
    self.assertIsNone(self.screen.active)
    self.assertEqual(self.history()[0]['reason'], 'idle')
    grant = self.begin()
    for _ in range(30):
      self.act('activity')
      self.clock.advance(240)
    self.assertEqual(self.app.now(), grant['until'])
    self.act('activity', 409)
    self.assertEqual(self.history()[0]['reason'], 'expired')

  def test_membership_private_controls_and_navigation(self):
    stranger = self.agent(self.own, f'other{self.seq}')
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='mcp' WHERE principal_id=?", (self.pid,))
      c.execute("UPDATE principals SET mcp_read_all=1 WHERE id=?", (self.pid,))
    other = self.api(self.own, 'POST', 'projects', dict(name='Review', member_ids=[stranger.pid]))['project']
    self.guest('Reader')
    self.begin(False)
    self.assertEqual(self.tool('composer_read'), {'status': 'unarmed'})
    other_dm = self.api(self.own, 'POST', 'messages', dict(to=stranger.pid, body='Other'))['message']
    for cid in (other['conversation_id'], other_dm['conversation_id'], True):
      self.act('share', 403, conversation_id=cid)
    dm = self.api(self.own, 'POST', 'messages', dict(to=self.pid, body='Hello'))['message']
    task = self.api(self.own, 'POST', f"projects/{self.project['id']}/tasks",
                    dict(title='Review', assignee_ids=[self.pid]))['task']
    for cid in (dm['conversation_id'], task['conversation_id'], self.cid):
      self.act('share', conversation_id=cid)
    self.assertEqual(self.read()['status'], 'ok')
    self.assertEqual(self.tool('composer_read', conversation_id=dm['conversation_id']), {'status': 'changed'})
    result, key = self.command(dict(kind='chat', conversation_id=self.cid))
    self.act('claim', command_id=key)
    self.act('ack', command_id=key, status='ok', page=dict(at='chat', conversation_id=self.cid))
    self.assertEqual(result.result()['status'], 'ok')
    self.assertIsNone(self.status()['session']['armed_conversation_id'])
    for at in ('admin', 'settings', 'members', 'credentials', 'question_card', 'calendar', 'external'):
      self.act('share', conversation_id=self.cid)
      result, key = self.command(action='composer_read')
      self.act('claim', command_id=key, **dict(self.guard, at=at))
      self.assertTrue(self.status()['session']['paused'])
      self.assertNotIn('text', result.result())
      self.act('resume')
    for kind in ('human_dm', 'agent_guest', 'agent_agent'):
      with self.app.db.tx() as c:
        c.execute('UPDATE conversations SET kind=? WHERE id=?', (kind, self.cid))
      self.act('share', 403, conversation_id=self.cid)

  def test_revocation_between_claim_and_ack(self):
    self.begin()
    result, key = self.command(action='composer_read')
    self.act('claim', command_id=key, **self.guard)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.pid))
    self.act('ack', 409, command_id=key, status='ok', composer=self.draft, **self.guard)
    self.assertEqual(result.result(), {'status': 'changed'})
    self.assertIsNone(self.status()['session']['armed_conversation_id'])
    self.app.set_senator(self.pid, False)
    self.assertIsNone(self.screen.active)
    self.app.set_senator(self.pid, True)
    self.act('start', 403, mode='full', agent_id=self.pid)
    self.begin(False)
    with self.app.db.tx() as c:
      self.app._issue_credential(c, self.pid, None, self.app.now())
    self.assertIsNone(self.screen.active)
    self.begin(False)
    self.app.reset_password('owner', PASSWORD)
    self.assertIsNone(self.screen.active)

  def test_browser_idle_and_redaction(self):
    self.begin()
    for guard in [dict(idle_ms=2499), dict(pointer_down=True), dict(composing=True), dict(idle_ms=None)]:
      result, key = self.command(action='composer_read')
      self.act('claim', command_id=key, **dict(self.guard, **guard))
      self.assertEqual(result.result(), {'status': 'typing'})
    result, key = self.command(action='composer_read')
    self.act('claim', command_id=key, **self.guard)
    self.act('ack', command_id=key, status='ok', composer=self.draft, **dict(self.guard, composing=True))
    self.assertEqual(result.result(), {'status': 'typing'})
    secret = 'Bearer ' + 'example123' * 3
    data = self.read(dict(self.draft, text=secret, attachment_names=[secret], route='ignored', mode='ignored'))
    self.assertNotIn(secret, json.dumps(data))
    self.assertNotIn('mode', data)
    self.assertNotIn('route', data)
    self.assertEqual(self.tool('composer_edit', conversation_id=self.cid, rev=data['rev'],
                               old_text='example', new_text='change'), {'status': 'changed'})
    self.assertEqual(self.read(dict(self.draft, conversation_id=self.cid+1)), {'status': 'changed'})

  def test_compare_and_swap_exact_source_unique_and_metadata(self):
    self.begin()
    for changed in [dict(text='other'), dict(rev=9), dict(attachment_names=[]), dict(conversation_id=self.cid+1)]:
      rev = self.read()['rev']
      result, key = self.command(action='composer_edit', conversation_id=self.cid, rev=rev,
                                 old_text='Notes', new_text='New')
      self.act('claim', command_id=key, composer=dict(self.draft, **changed), **self.guard)
      self.assertEqual(result.result(), {'status': 'changed'})
    for old in ('missing', 'aa'):
      draft = dict(self.draft, text='aaa')
      rev = self.read(draft)['rev']
      result, key = self.command(action='composer_edit', conversation_id=self.cid, rev=rev, old_text=old, new_text='b')
      self.act('claim', command_id=key, composer=draft, **self.guard)
      self.assertEqual(result.result(), {'status': 'changed'})
    rev = self.read()['rev']
    for change in (dict(rev=rev+1), dict(conversation_id=self.cid+1), dict(old_text=''), dict(rev=True)):
      args = dict(conversation_id=self.cid, rev=rev, old_text='review', new_text='change')
      self.assertEqual(self.tool('composer_edit', **dict(args, **change)), {'status': 'changed'})
    self.assertNotIn('live_edit_id', self.edit(post=dict(self.draft, rev=8, text='drift')))
    self.assertNotIn('live_edit_id', self.edit(post=dict(self.draft, rev=8, text='Notes for tomorrow', attachment_names=[])))

  def test_undo_after_stop_and_transactional_credit(self):
    self.begin()
    self.read()
    send = self.chat + '/messages'
    self.assertFalse(self.api(self.own, 'POST', send, dict(body='Read only'))['message'].get('draft_attribution'))
    first = self.edit()['live_edit_id']
    second = self.edit()['live_edit_id']
    self.act('stop')
    self.act('undo', conversation_id=self.cid, live_edit_id=second)
    self.api(self.own, 'POST', send, dict(body='Undone', live_edit_id=second), 409)
    self.api(self.owner(), 'POST', send, dict(body='Other session', live_edit_id=first), 409)
    self.api(self.own, 'POST', 'messages', dict(body='Other chat', to=self.pid, live_edit_id=first), 409)
    msg = dict(body='Edited later', live_edit_id=first, client_msg_id='live-credit-test')
    sent = self.api(self.own, 'POST', send, msg)['message']
    self.assertEqual(sent['draft_attribution']['kind'], 'drafted_with')
    self.assertTrue(self.api(self.own, 'POST', send, msg)['duplicate'])
    self.api(self.own, 'POST', send, dict(body='Reuse', live_edit_id=first), 409)
    self.assertEqual(self.app.db.one('SELECT text FROM screen_drafts WHERE used_message_id=?', (sent['id'],))[0], '')

  def test_no_content_in_database_or_pokes_and_audit_retention(self):
    grant = self.begin()
    start = self.screen.seq
    last = self.app.events.latest_id()
    edit = self.edit()['live_edit_id']
    self.act('pause', reason='user free text')
    self.assertEqual(last, self.app.events.latest_id())
    pokes = self.screen.since(start, self.screen.active.auth)[1]
    events = self.history()
    self.assertTrue({'start', 'share', 'composer_read', 'composer_edit', 'pause'} <= {r['event_kind'] for r in events})
    cutoff = self.api(self.own, 'GET', 'screen/history?limit=1')['next_before']
    self.assertLess(self.api(self.own, 'GET', f'screen/history?before={cutoff}')['events'][0]['id'], cutoff)
    with self.app.db.lock:
      dump = '\n'.join(self.app.db.conn.iterdump())
    for marker in ('Notes for review', 'tomorrow', 'summary.pdf', 'user free text', grant['id'], edit):
      self.assertNotIn(marker, str(pokes) + dump + str(events))
    self.assertIsNone(self.current())
    with self.app.db.tx() as c:
      for verb in ("UPDATE screen_access_audit SET reason='changed'", "DELETE FROM screen_access_audit"):
        with self.assertRaises(sqlite3.IntegrityError):
          c.execute(verb)
      for offset in (0, 1):
        screen_access.audit(c, self.app.now() - screen_access.RETENTION + offset, self.pid, 'allow')
    self.app.sweep_maintenance()
    self.assertEqual(self.app.db.one('SELECT min(created_at) FROM screen_access_audit')[0],
                     self.app.now() - screen_access.RETENTION + 1)
    self.assertIsNone(screen.Screen(self.app).active)
    self.api(self.own, 'POST', 'auth/logout', {})
    self.assertIsNone(self.screen.active)


class AccessStorage(unittest.TestCase):
  setUp = storage.CalendarStorageTests.setUp
  shape = storage.CalendarStorageTests.shape
  assert_version = storage.CalendarStorageTests.assert_version

  def run_tool(self, expected, *args):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
      code = downgrade_v76.main([str(self.path), *args])
    self.assertEqual(code, expected, buf.getvalue())
    self.assertNotIn('public-ref', buf.getvalue())

  def test_schema_and_empty_downgrade_roundtrip(self):
    self.assertEqual(db.SCHEMA_VERSION, 80)
    as_v77(self.path)
    self.run_tool(0, '--dry-run')
    self.run_tool(0, '--yes')
    self.run_tool(2, '--yes')
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 76)
      self.assertFalse(any('screen_access' in r[1] for r in self.shape(c)))
    bad = db._schema_sql().replace('-- Screen access v77 end', 'INVALID;\n-- Screen access v77 end')
    with patch.object(db, '_schema_sql', return_value=bad), self.assertRaises(sqlite3.Error):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      self.assert_version(c, 76)
      self.assertFalse(any('screen_access' in r[1] for r in self.shape(c)))
    with closing(db.Database(self.path)) as store:
      store._migrate_v77()
      store._migrate_v78()
      store._migrate_v79()
      store._migrate_v80()
      self.assert_version(store.conn, 80)
      self.assertEqual(store.one('PRAGMA temp_store')[0], 2)
      self.assertEqual(self.current, self.shape(store.conn))

  def test_backup_restore_and_private_export(self):
    as_v76(self.path)
    with closing(db.Database(self.path)) as store, store.tx() as c:
      c.execute("INSERT INTO principals(id,kind,role,display_name,status,created_at) "
                "VALUES(2,'agent','senator','Guide','admitted',1)")
      c.execute('INSERT INTO screen_access_eligibility(principal_id) VALUES(2)')
      self.assertEqual(c.execute('SELECT full_access_allowed FROM screen_access_eligibility').fetchone()[0], 0)
      c.execute('UPDATE screen_access_eligibility SET full_access_allowed=1')
      screen_access.audit(c, 123, 2, 'start', 'public-ref')
    snap, restored = self.folder/'backup', self.folder/'restored'/'copy'
    rows = backup.backup(self.path, snap)['rows']
    copy = backup.restore(snap, restored)['rows']
    for table in downgrade_v76.TABLES:
      self.assertEqual((rows[table], copy[table]), (1, 1))
    as_v77(self.path)
    self.run_tool(2, '--yes')
    self.run_tool(2, '--yes', '--force')
    args = ('--yes', '--force', '--export', str(self.out))
    self.out.write_bytes(b'existing')
    self.run_tool(2, *args)
    self.assertEqual(self.out.read_bytes(), b'existing')
    self.out.unlink()
    if os.name == 'posix':
      self.out.symlink_to(self.folder/'new-file')
      self.run_tool(2, *args)
      self.assertTrue(self.out.is_symlink())
      self.out.unlink()
    with patch.object(downgrade_v76.os, 'fsync', side_effect=OSError('write failed')):
      self.run_tool(2, *args)
    self.assertFalse(self.out.exists())
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute("INSERT INTO task_history(task_id,kind,summary,created_at) VALUES(999,'created','Legacy',1)")
    self.run_tool(0, '--dry-run')
    self.run_tool(0, *args)
    if os.name == 'posix':
      self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
    data = json.loads(self.out.read_text('utf8'))
    self.assertEqual(data['schema_version'], 77)
    self.assertEqual(data['screen_access_eligibility'], [dict(principal_id=2, full_access_allowed=1)])
    self.assertEqual(data['screen_access_audit'][0]['session_ref'], 'public-ref')
    self.assertEqual(data['sqlite_sequence']['screen_access_audit'], 1)
    with closing(db.Database(self.path)) as store:
      self.assertEqual(store.one('PRAGMA foreign_key_check')[0], 'task_history')
      self.assertEqual(self.current, self.shape(store.conn))
      for table in downgrade_v76.TABLES:
        self.assertEqual(store.one(f'SELECT count(*) FROM {table}')[0], 0)

  def test_reject_orphaned_access_rows(self):
    as_v77(self.path)
    for table, statement in (('screen_access_audit',
                              "INSERT INTO screen_access_audit(principal_id,event_kind,outcome,created_at) "
                              "VALUES(55,'start','ok',1)"),
                             ('screen_access_eligibility', 'INSERT INTO screen_access_eligibility VALUES(55,1)')):
      with closing(sqlite3.connect(self.path)) as c, c:
        c.execute(statement)
      self.run_tool(2, '--dry-run')
      self.run_tool(2, '--yes', '--force', '--export', str(self.out))
      self.assertFalse(self.out.exists())
      with closing(sqlite3.connect(self.path)) as c, c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 77)
        self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchone()[0], table)
        c.execute("INSERT INTO meta VALUES('screen_access_prune_before','99')")
        c.execute(f'DELETE FROM {table}')
        c.execute("DELETE FROM meta WHERE key='screen_access_prune_before'")


if __name__ == '__main__':
  unittest.main()
