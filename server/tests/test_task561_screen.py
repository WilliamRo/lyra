"""Task #561. Exercise the broker through real Owner cookies, agent REST and MCP."""
from contextlib import closing, redirect_stdout, redirect_stderr
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS), str(TESTS.parents[1] / 'scripts')]
import downgrade_v78 as rollback
from lyra_server import backup, db, screen, screen_access
from schema_fixtures import as_v79
import test_task536_calendar_storage as storage
import test_task549_screen as guide
import test_task554_access as access


class LeaseStorage(unittest.TestCase):
  setUp = storage.CalendarStorageTests.setUp
  shape = storage.CalendarStorageTests.shape
  assert_version = storage.CalendarStorageTests.assert_version

  def downgrade(self, expected, *args):
    with closing(sqlite3.connect(self.path)) as c:
      if c.execute('PRAGMA user_version').fetchone()[0] == 80:
        as_v79(self.path)
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
      self.assertEqual(rollback.main([str(self.path), *args]), expected, buf.getvalue())
    self.assertNotIn('example-ref', buf.getvalue())

  def test_rebuild_and_rollback_preserve_receipts_triggers_and_sequence(self):
    self.assertIn('screen_leases', backup.TABLES)
    self.downgrade(0, '--yes')
    with closing(sqlite3.connect(self.path)) as c, c:
      self.assert_version(c, 78)
      screen_access.audit(c, 10, 1, 'send', 'example-ref', rev=9)
      c.execute("UPDATE sqlite_sequence SET seq=42 WHERE name='screen_access_audit'")
      c.execute("INSERT INTO task_history(task_id, kind, summary, created_at) VALUES(99999,'created','Legacy',1)")
      previous = self.shape(c)
    bad = db._schema_sql().replace('-- Screen lease v79 end', 'INVALID;\n-- Screen lease v79 end')
    with patch.object(db, '_schema_sql', return_value=bad), self.assertRaises(sqlite3.Error):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      self.assertEqual(self.shape(c), previous)
      self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 78)
    with closing(db.Database(self.path)) as store, store.tx() as c:
      self.assertEqual(self.shape(c), self.current)
      self.assertEqual(store._version(), 80)
      screen_access.audit(c, 11, 1, 'attach', 'example-ref')
      self.assertEqual([r[0] for r in c.execute('SELECT id FROM screen_access_audit ORDER BY id')], [1, 43])
      for sql in ('DELETE FROM screen_access_audit', "UPDATE screen_access_audit SET outcome='unknown'"):
        with self.assertRaises(sqlite3.IntegrityError):
          c.execute(sql)
      with self.assertRaises(sqlite3.IntegrityError):
        screen_access.audit(c, 12, 1, 'arbitrary')
    self.downgrade(0, '--dry-run')
    self.downgrade(2, '--yes')
    self.downgrade(2, '--yes', '--force', '--export', str(self.path))
    self.downgrade(0, '--yes', '--force', '--export', str(self.out))
    if os.name != 'nt':
      self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
    self.assertEqual([e['id'] for e in json.loads(self.out.read_text('utf8'))['screen_access_audit']], [1, 43])
    with closing(sqlite3.connect(self.path)) as c:
      self.assertEqual(self.shape(c), previous)
      self.assertEqual(c.execute('SELECT id,event_kind,revision FROM screen_access_audit').fetchall(), [(1,'send',9)])
      self.assertEqual(c.execute("SELECT seq FROM sqlite_sequence WHERE name='screen_access_audit'").fetchone()[0], 43)
      with self.assertRaises(sqlite3.IntegrityError):
        screen_access.audit(c, 13, 1, 'attach')
      with self.assertRaises(sqlite3.IntegrityError):
        c.execute('DELETE FROM screen_access_audit')

  def test_unused_and_fully_pruned_audit_sequences_round_trip(self):
    query = "SELECT seq FROM sqlite_sequence WHERE name='screen_access_audit'"
    for expected in (None, (1,)):
      with closing(sqlite3.connect(self.path)) as c:
        self.assertEqual(c.execute(query).fetchone(), expected)
      self.downgrade(0, '--yes')
      with closing(sqlite3.connect(self.path)) as c:
        self.assertEqual(c.execute(query).fetchone(), expected)
      with closing(db.Database(self.path)) as store, store.tx() as c:
        seq = c.execute(query).fetchone()
        self.assertEqual(tuple(seq) if seq else None, expected)
        screen_access.audit(c, 1, 1, 'look')
        self.assertEqual(c.execute('SELECT id FROM screen_access_audit').fetchone()[0], 2 if expected else 1)
        screen_access.prune(c, 2 + screen_access.RETENTION)
        self.assertIsNone(c.execute('SELECT 1 FROM screen_access_audit').fetchone())

  def test_dangling_audit_blocks_migration_and_rollback(self):
    with closing(sqlite3.connect(self.path)) as c, c:
      screen_access.audit(c, 5, 99999, 'look')
    self.downgrade(2, '--yes')
    with closing(sqlite3.connect(self.path)) as c, c:
      c.execute('BEGIN')
      rollback.revert(c)
    with self.assertRaises(sqlite3.IntegrityError):
      db.Database(self.path)
    with closing(sqlite3.connect(self.path)) as c:
      self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 78)


class UnifiedCase(guide.DraftCase):
  tool = guide.ScreenTests.tool
  command = access.AccessTests.command
  history = access.AccessTests.history
  read = access.AccessTests.read
  edit = access.AccessTests.edit

  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    self.pid = self.author.pid
    self.session, self.epoch, self.load = '', None, 'first-document'
    self.pool = guide.ThreadPoolExecutor(2)
    self.addCleanup(self.pool.shutdown)
    self.app.settings.screen_control_v2 = True
    self.restart()
    self.addCleanup(lambda: self.app.screen.invalidate())
    self.guard = dict(at='chat', conversation_id=self.cid, idle_ms=2500, composing=False, pointer_down=False)
    self.draft = dict(text='Notes for review', conversation_id=self.cid, rev=7, selection=[0, 0],
                      reply_target_id=None, attachment_names=['summary.pdf'], wake_handles=[])

  def status(self, who=None, tab=guide.TAB, load=None):
    return self.api(who or self.own, 'GET', 'screen?tab_id=' + tab + '&load_id=' + (load or self.load))

  def act(self, op, expected=200, who=None, **args):
    if op in ('claim', 'ack'):
      args.setdefault('grant_epoch', self.epoch)
    if op == 'ack':
      args.setdefault('n', 1)
    if op in ('start', 'allow') and args.get('mode') == 'unified':
      args.setdefault('load_id', self.load)
    out = guide.ScreenTests.act(self, op, expected, who, **args)
    if expected == 200 and op in ('start', 'allow') and 'session' in out:
      self.epoch = out['session'].get('grant_epoch')
    return out

  def probe(self, op=None, **blocks):
    future, key = self.command(action='discover', **({'op': op} if op else {}))
    self.assertEqual(self.status()['command_action'], 'discover')
    claim = self.act('claim', command_id=key, step_ack=True)
    self.assertEqual(claim['command_id'], key)
    self.assertEqual(claim['now'], self.app.now())
    self.assertNotIn('steps', claim)
    self.assertTrue(set(blocks) <= set(claim['ops']))
    answer = {name: blocks.get(name) for name in claim['ops']}
    ack = self.act('ack', command_id=key, n=0, ops=answer)
    self.assertEqual(ack, {'now': self.app.now(), 'next': False})
    return future.result(1)

  def restart(self):
    self.app.screen = self.screen = screen.Screen(self.app)

  def start(self, **kwargs):
    grant = self.act('start', agent_id=self.pid, mode='unified', **kwargs)['session']
    self.session = grant['id']
    self.assertEqual(grant['scope'], 'unified')
    return grant

  def check_gate(self, op, reason):
    if reason is None and self.screen.active and self.screen.active.lease and op in ('look', *screen.ops.RUN_OPS):
      state = self.probe(op)['operations'][op]
    else:
      state = self.tool('discover', op=op)['operations'][op]
    self.assertEqual(state['blocked_reason'], reason, state)
    self.assertEqual(state['usable_now'], reason is None)
    if reason:
      args = state['example'].copy()
      actual = self.tool(args.pop('action'), **args)
      for key in ('available', 'granted', 'usable_now', 'blocked_reason', 'clears'):
        self.assertEqual(state[key], actual[key], (op, actual))
    return state


class Unified(UnifiedCase):
  def test_discovery_before_grant_parity_and_ineligible(self):
    snap = self.tool('discover')
    self.assertEqual(snap['state'], 'inactive')
    self.assertNotIn('window', snap)
    self.assertEqual(set(snap['operations']), set(screen.ops.OPS))
    self.assertEqual(self.api(self.author, 'POST', 'screen/tool', dict(action='discover')), snap)
    other = self.agent(self.own, f'sky{self.seq}')
    self.api(other, 'POST', 'screen/tool', dict(action='discover'), 403)
    self.assertEqual(self.tool('discover', who=other)['error'], 'forbidden')
    for name in screen.ops.OPS:
      self.check_gate(name, None if name in ('discover','ask') else 'inactive')
    for args in (dict(action='send'), dict(action='run', op='stop'), dict(action='run', op='look'),
                 dict(action='ask', reason='bad\nreason'), dict(action='ask', reason='x'*241),
                 dict(action='discover', op=[]), dict(action='go', target={}, url='x')):
      self.api(self.author, 'POST', 'screen/tool', args, 422)

  def decision(self, agent):
    # Exercise the real delivery envelope and the same authority check as the host.
    with patch.object(sys, 'path', [str(TESTS.parents[1] / 'connectors/legatus/scripts'), *sys.path]):
      from legatuslib.session import turn_scope
      from legatuslib.policy import delivery_tier
    msg = self.claim(agent)['message']
    self.assertIsNotNone(msg)
    self.assertEqual(msg['conversation_kind'], 'owner_agent')
    self.assertEqual(msg['recipient']['id'], agent.pid)
    self.assertEqual(msg['sender']['kind'], 'owner')
    self.assertEqual(delivery_tier(msg), 'owner')
    self.assertTrue(turn_scope([msg], 'full_access', {'teammate_unrestricted': False})[2])
    self.assertNotIn(self.load, msg['body'])
    self.assertNotIn(guide.TAB, msg['body'])
    self.assertNotIn('untrusted', msg['body'])
    return msg['body']

  def test_pending_deadline_snapshot_stop_and_timeout(self):
    now = self.app.now()
    self.assertEqual(self.tool('ask', reason='First request'), {'status': 'pending'})
    first = self.status()['ask']
    self.assertEqual(first['until'], now + 900)
    self.assertEqual(first['agent']['role'], 'senator')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name='Renamed' WHERE id=?", (self.pid,))
    self.clock.advance(899)
    self.assertEqual(self.tool('ask', reason='Changed')['status'], 'pending')
    self.assertEqual(self.status(tab=guide.OTHER)['ask'], first)
    self.clock.advance(1)
    self.assertNotIn('ask', self.status())
    self.act('allow', 409, request_id=first['id'], mode='unified')
    self.assertEqual(self.tool('ask')['status'], 'timed_out')
    self.clock.advance(600)
    self.assertEqual(self.tool('ask')['status'], 'pending')
    current = self.status()['ask']
    self.assertNotEqual(current['id'], first['id'])
    self.assertEqual(current['agent']['display_name'], 'Renamed')
    self.assertEqual(self.tool('stop')['status'], 'stopped')
    self.assertNotIn('ask', self.status())
    self.act('decline', 409, request_id=current['id'])
    self.assertIsNone(self.claim(self.author)['message'])

  def test_allow_wakes_only_requester_from_authenticated_click(self):
    self.tool('ask', reason='untrusted text')
    key = self.status()['ask']['id']
    self.act('allow', 401, who=self.author, request_id=key, mode='unified')
    self.act('allow', 409, request_id='wrong', mode='unified')
    self.act('allow', 422, request_id=key, mode='unified', duration_sec=0)
    self.assertIsNone(self.claim(self.author)['message'])
    with patch.object(self.app, 'delivery_cv_notify', wraps=self.app.delivery_cv_notify) as wake:
      reply = self.act('allow', request_id=key, mode='unified', tab_kind='phone',
                       agent_id=999999, body='untrusted', duration_sec=3600)
      wake.assert_called_once()
    self.assertNotIn('ask', reply)
    self.assertNotIn('ask', self.status(tab=guide.OTHER))
    session = reply['session']
    self.act('allow', 409, request_id=key, mode='unified', tab_id=guide.OTHER)
    body = self.decision(self.author)
    for field in ('allowed', 'lease_id=' + session['id'], 'until=' + str(session['until']),
                  'tab_kind=phone', 'scope=unified', 'must_reobserve=false', 'screen look'):
      self.assertIn(field, body)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages WHERE recipient_id=?', (self.pid,))[0], 1)

  def test_decline_wake_and_cooldown_across_tabs(self):
    self.tool('ask', reason='untrusted request')
    key = self.status()['ask']['id']
    until = self.app.now() + 3600
    result = self.act('decline', request_id=key, tab_id=guide.OTHER, reason='untrusted reason')
    self.assertNotIn('ask', result)
    self.assertNotIn('ask', self.status())
    self.act('decline', 409, request_id=key)
    body = self.decision(self.author)
    self.assertIn('declined', body)
    self.assertIn('cooldown_until=' + str(until), body)
    self.assertNotIn('lease_id', body)
    self.clock.advance(3599)
    self.assertEqual(self.api(self.author, 'POST', 'screen/tool', {'action': 'ask'})['status'], 'declined')
    self.clock.advance(1)
    self.assertEqual(self.tool('ask')['status'], 'pending')

  def test_handover_wakes_are_private_and_atomic(self):
    old = self.start()
    other = self.agent(self.own, f'next{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    self.tool('ask', other, reason='untrusted')
    pending = self.status()['ask']
    self.assertTrue(pending['handover'])
    def accept(expected):
      return self.act('allow', expected, request_id=pending['id'], mode='unified', tab_kind='untrusted')

    future, key = self.command()
    self.act('claim', command_id=key)
    send = self.app._queue_screen_notice

    def fail_second(*args, **kwargs):
      if kwargs['to'] == self.pid:
        raise screen.ApiError(409, 'delivery_failed')
      return send(*args, **kwargs)

    with patch.object(self.app, '_queue_screen_notice', side_effect=fail_second):
      accept(409)
    self.assertEqual(self.status()['ask'], pending)
    self.assertEqual(self.status()['session']['id'], old['id'])
    self.assertFalse(future.done())
    self.assertIsNone(self.claim(other)['message'])
    self.assertIsNone(self.claim(self.author)['message'])
    new = accept(200)['session']
    self.assertEqual(future.result(1)['status'], 'unknown')
    incoming = self.decision(other)
    outgoing = self.decision(self.author)
    self.assertIn('lease_id=' + new['id'], incoming)
    self.assertIn('tab_kind=browser', incoming)
    self.assertIn('handed over', outgoing)
    self.assertNotIn(old['id'], incoming)
    self.assertNotIn(new['id'], outgoing)
    self.assertEqual(self.tool('look')['status'], 'inactive')

  def test_decline_keeps_controller_and_owner_stop_clears_pending_handover(self):
    old = self.start()
    other = self.agent(self.own, f'peer{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    self.tool('ask', other)
    self.act('decline', request_id=self.status()['ask']['id'])
    self.assertIn('declined', self.decision(other))
    self.assertEqual(self.status()['session']['id'], old['id'])
    self.assertIsNone(self.claim(self.author)['message'])
    third = self.agent(self.own, f'peerb{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': third.pid})
    self.assertEqual(self.tool('ask', third)['status'], 'pending')
    key = self.status()['ask']['id']
    self.act('stop', 409, session_id='stale')
    self.assertEqual(self.status()['ask']['id'], key)
    self.act('stop')
    self.assertNotIn('ask', self.status())
    self.act('allow', 409, request_id=key, mode='unified')
    self.assertIsNone(self.claim(third)['message'])

  def test_old_tab_allow_does_not_send_a_unified_lease(self):
    self.tool('ask')
    grant = self.act('allow', request_id=self.status()['ask']['id'])['session']
    body = self.decision(self.author)
    self.assertIn('scope=look_and_show', body)
    self.assertNotIn(grant['id'], body)
    self.assertNotIn('lease_id', body)

  def test_decisions_only_reach_the_recipient_claim(self):
    incoming = self.agent(self.own, f'new{self.seq}')
    observer = self.agent(self.own, f'watch{self.seq}')
    for peer in (incoming, observer):
      self.api(self.own, 'POST', 'senate/senators', {'principal_id': peer.pid})
    self.start()
    # Seed real DMs so spectator access is proven by a visible control row.
    chats = {}
    for peer in (incoming, self.author):
      public = self.api(peer, 'POST', 'messages', {'to': 'owner', 'body': 'Visible control row'})['message']
      chats[peer.pid] = public['conversation_id']

    def invisible(recipient, mid, *terms):
      cid = chats[recipient.pid]
      url = f'conversations/{cid}/messages'
      for viewer in (observer, self.author, incoming):
        with self.subTest(viewer=viewer.handle, notice=mid):
          data = self.api(viewer, 'GET', url)
          self.assertEqual([m['body'] for m in data['messages']], ['Visible control row'])
          self.assertEqual(data['total_count'], 1)
          self.api(viewer, 'GET', url + f'?around={mid}', expected=404)
          self.api(viewer, 'GET', f'messages/{mid}/location', expected=404)
          self.api(viewer, 'GET', f'messages/{mid}/lifecycle', expected=404)
          hist = self.api(viewer, 'GET', 'history?with=' + ('owner' if viewer == recipient else recipient.handle))
          for term in terms:
            self.assertNotIn(term, str(hist['messages']))
          for term in (*terms, str(mid)):
            matches = self.api(viewer, 'GET', 'messages/search?q=' + term)['results']
            self.assertNotIn(mid, [m['id'] for m in matches])
            for secret in terms:
              self.assertNotIn(secret, str(matches))
      self.assertEqual(self.api(self.own, 'GET', url + '?compact_runs=1')['total_count'], 1)
      self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (mid,))[0], '')

    def anchor(peer):
      return self.app.db.one('SELECT max(id) FROM messages WHERE recipient_id=?', (peer.pid,))[0]

    self.tool('ask', incoming)
    key = self.status()['ask']['id']
    grant = self.act('allow', mode='unified', request_id=key)['session']
    mid, old = anchor(incoming), anchor(self.author)
    invisible(incoming, mid, grant['id'], 'lease_id', 'must_reobserve')
    invisible(self.author, old, 'handed')
    self.assertIsNone(self.claim(observer)['message'])
    self.assertIn('handed over', self.decision(self.author))
    self.restart()
    notice = self.claim(incoming)
    self.assertEqual(notice['message']['id'], mid)
    self.assertIn(grant['id'], notice['message']['body'])
    self.api(observer, 'POST', f"deliveries/{notice['lease_id']}/delivered", {}, 403)
    self.api(incoming, 'POST', f"deliveries/{notice['lease_id']}/delivered", {})
    invisible(incoming, mid, grant['id'], 'lease_id', 'must_reobserve')
    self.assertFalse(self.app.db.one('SELECT 1 FROM meta WHERE instr(value,?)>0', (grant['id'],)))
    self.tool('stop', incoming)
    self.tool('ask', incoming)
    self.act('decline', request_id=self.status()['ask']['id'])
    declined = anchor(incoming)
    invisible(incoming, declined, 'cooldown_until', 'declined')
    self.assertIn('cooldown_until', self.decision(incoming))
    invisible(incoming, declined, 'cooldown_until', 'declined')

  def test_decision_separate_from_chat_batch_and_reply(self):
    self.tool('ask')
    grant = self.act('allow', mode='unified', request_id=self.status()['ask']['id'])['session']
    normal = self.api(self.own, 'POST', 'messages', {'to': self.pid, 'body': 'Ordinary message'})['message']
    batch = self.api(self.author, 'POST', 'deliveries/claim?limit=10&coalesce_conv=1&wait=0')
    self.assertEqual(len(batch['items']), 1)
    delivery = batch['items'][0]
    mid = delivery['message']['id']
    self.assertIn(grant['id'], delivery['message']['body'])
    self.assertEqual(delivery['message']['mode'], 'queue')
    self.api(self.author, 'POST', 'deliveries/ack-batch', {
        'leases': [{'lease_id': delivery['lease_id'], 'outcome': 'delivered'}]})
    self.assertEqual(self.claim(self.author)['message']['id'], normal['id'])
    self.api(self.author, 'PUT', f'messages/{mid}/progress', {'phase': 'done'})
    self.api(self.author, 'PUT', f'messages/{mid}/reactions/ok')
    reply = self.api(self.author, 'POST', f'messages/{mid}/reply', {'body': 'Ready'})['message']
    self.assertIsNone(reply['reply_to'])
    transcript = self.api(self.author, 'GET', 'history?with=owner')
    self.assertEqual([m['body'] for m in transcript['messages']], ['Ordinary message', 'Ready'])
    self.assertNotIn(grant['id'], str(transcript))

  def test_notice_retry_cleanup_and_no_public_activity(self):
    self.tool('ask')
    start = self.app.events.latest_id()
    self.act('decline', request_id=self.status()['ask']['id'])
    first = self.claim(self.author)
    msg = first['message']
    key = f"screen_notice:{self.pid}:{msg['id']}"
    self.clock.advance(self.app.settings.lease_sec + 1)
    again = self.claim(self.author)
    self.assertEqual(again['message']['body'], msg['body'])
    self.assertNotEqual(again['lease_id'], first['lease_id'])
    self.api(self.author, 'POST', f"deliveries/{first['lease_id']}/delivered", {}, 409)
    self.assertIsNotNone(self.app.db.one('SELECT value FROM meta WHERE key=?', (key,)))
    ack = f"deliveries/{again['lease_id']}/failed"
    self.api(self.author, 'POST', ack, {'reason': 'offline'})
    self.assertTrue(self.api(self.author, 'POST', ack, {})['idempotent'])
    self.assertIsNone(self.app.db.one('SELECT value FROM meta WHERE key=?', (key,)))
    self.assertEqual(self.app.events.latest_id(), start)
    self.assertIsNone(self.claim(self.author)['message'])

  def test_notice_is_dropped_if_recipient_loses_screen_access(self):
    self.tool('ask')
    self.act('decline', request_id=self.status()['ask']['id'])
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role=NULL WHERE id=?", (self.pid,))
    normal = self.api(self.own, 'POST', 'messages', {'to': self.pid, 'body': 'Next message'})['message']
    self.assertEqual(self.claim(self.author)['message']['id'], normal['id'])
    self.assertFalse(self.app.db.one('SELECT 1 FROM meta WHERE key GLOB ?', (f'screen_notice:{self.pid}:*',)))

  def test_legacy_decisions_remain_silent(self):
    self.app.settings.screen_control_v2 = False
    self.restart()
    self.tool('ask')
    pending = self.status()['ask']
    self.assertEqual(pending['until'], self.app.now() + 60)
    self.act('decline', request_id=pending['id'])
    self.clock.advance(3600)
    self.tool('ask')
    self.act('allow', request_id=self.status()['ask']['id'])
    self.assertIsNone(self.claim(self.author)['message'])

  def test_consent_is_frozen_and_legacy_tab_is_limited(self):
    self.tool('ask', reason='Initial request')
    key = self.status()['ask']['id']
    self.tool('ask', reason='Rewritten request')
    self.assertEqual(self.status()['ask']['reason'], 'Initial request')
    self.check_gate('look', 'awaiting_owner')
    self.act('allow', 422, request_id=key, mode='unified', duration_sec=7201)
    old = self.act('allow', request_id=key)['session']
    self.session = old['id']
    self.assertEqual(old['scope'], 'look_and_show')
    for op in ('look','show'):
      self.check_gate(op, None)
    for op in ('composer_edit','composer_read','go','arrange','point','find','run'):
      self.check_gate(op, 'limited')
    self.assertFalse(self.app.db.one('SELECT * FROM screen_leases'))
    self.act('share', 403, conversation_id=self.cid)
    self.act('allow', 409, request_id=key, mode='unified')

  def test_old_tab_grant_times_out_even_with_ongoing_agent_commands(self):
    self.tool('ask')
    self.session = self.act('allow', request_id=self.status()['ask']['id'])['session']['id']
    self.clock.advance(899)
    self.check_gate('show', None)
    future, key = self.command()
    self.act('claim', command_id=key)
    self.clock.advance(1)
    self.screen.tick()
    self.assertIsNone(self.screen.active)
    self.assertEqual(future.result(1)['status'], 'unknown')
    self.act('ack', 409, command_id=key, status='ok', page={'at': 'projects'})
    self.check_gate('look', 'inactive')
    self.act('extend', 409)

  def test_old_tab_keep_going_requires_owner_and_respects_absolute_cap(self):
    start = self.app.now()
    grant = self.act('start', agent_id=self.pid)['session']
    self.session = grant['id']
    self.assertEqual(grant['until'], start + 900)
    self.act('extend', 409)
    for _ in range(8):
      self.clock.advance(800)
      self.act('extend', 409, tab_id=guide.OTHER)
      continued = self.act('extend')['session']
      self.assertEqual(continued['until'], min(start + 7200, self.app.now() + 900))
      self.assertEqual(continued['scope'], 'look_and_show')
      self.check_gate('composer_read', 'limited')
    self.clock.advance(799)
    self.act('extend', 409)
    self.clock.advance(1)
    self.check_gate('show', 'inactive')
    self.assertFalse(self.app.db.one('SELECT * FROM screen_leases'))

  def test_consul_and_handover_no_allowlist_or_unrelated_disclosure(self):
    self.api(self.own, 'POST', 'senate/consuls', {'principal_id': self.pid})
    self.assertEqual(self.tool('ask')['status'], 'pending')
    key = self.status()['ask']['id']
    self.session = self.act('allow', mode='unified', request_id=key)['session']['id']
    self.assertNotIn('session', self.status(tab=guide.OTHER))
    self.assertNotIn('session', guide.ScreenTests.status(self))
    other = self.agent(self.own, f'sky{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    self.assertNotIn('window', self.tool('discover', who=other))
    self.assertEqual(self.tool('stop', who=other)['status'], 'inactive')
    self.assertEqual(self.tool('ask', who=other)['status'], 'pending')
    pending = self.status()['ask']
    self.assertTrue(pending['handover'])
    f, key = self.command()
    self.act('claim', command_id=key)
    self.act('allow', request_id=pending['id'], mode='unified')
    self.assertEqual(f.result(1)['status'], 'unknown')
    self.act('ack', 409, command_id=key, status='ok')
    self.assertEqual(self.app.db.one('SELECT agent_id FROM screen_leases')[0], other.pid)
    self.assertEqual(self.tool('stop', who=other)['status'], 'stopped')
    self.assertFalse(self.app.db.one('SELECT * FROM screen_leases'))
    self.app.dismiss_consul(self.pid)

  def test_restart_recovers_same_tab_once_without_renewal(self):
    original = self.start()
    self.assertEqual(original['until'], self.app.now()+1800)
    self.assertEqual(original['idle_until'], self.app.now()+900)
    self.assertEqual(original['id'], original['session_ref'])
    self.assertNotIn(self.load, str(dict(self.app.db.one('SELECT * FROM screen_leases'))))
    self.clock.advance(100)
    self.act('activity')
    self.read()
    self.clock.advance(65)
    self.restart()
    self.check_gate('look', 'reconnecting')
    self.assertNotIn('session', self.status(tab=guide.OTHER))
    self.assertNotIn('session', self.status(who=self.owner()))
    self.assertNotIn('session', guide.ScreenTests.status(self))
    resumed = self.status()['session']
    self.assertEqual(resumed['until'], original['until'])
    self.assertEqual(resumed['idle_until'], original['idle_until']+100)
    self.assertEqual(resumed['grant_epoch'], original['grant_epoch']+1)
    self.assertEqual(resumed['id'], self.session)
    self.epoch = resumed['grant_epoch']
    self.assertEqual(resumed, self.status()['session'])
    self.assertTrue(resumed['must_reobserve'])
    self.assertNotIn('armed_conversation_id', resumed)
    self.assertNotIn('paused', resumed)
    self.check_gate('go', 'must_reobserve')
    self.check_gate('composer_read', 'must_reobserve')
    # Discovery must not count as a successful look.
    self.assertEqual([name for name, item in self.probe()['operations'].items()
                      if item['usable_now'] and name in ('look', 'go', 'show', 'composer_read')], ['look'])
    self.assertTrue(self.status()['session']['must_reobserve'])
    future, key = self.command()
    self.act('claim', command_id=key)
    self.act('ack', command_id=key, status='blocked', reason='protected')
    self.assertEqual(future.result(1)['blocked_reason'], 'protected')
    self.assertTrue(self.status()['session']['must_reobserve'])
    future, key = self.command()
    self.act('claim', command_id=key)
    self.act('ack', command_id=key, status='ok', page=dict(at='private', text='discard'))
    self.assertEqual(future.result(1), {'at': 'private'})
    self.assertFalse(self.status()['session']['must_reobserve'])
    self.check_gate('go', None)
    self.check_gate('composer_edit', 'read_required')

  def test_reload_finishes_work_without_detach_and_invalidates_old_epoch(self):
    self.status()
    # An Allow can bind the preceding GET even if POST has no load_id.
    grant = guide.ScreenTests.act(self, 'start', agent_id=self.pid, mode='unified')['session']
    self.session, self.epoch = grant['id'], grant['grant_epoch']
    f, key = self.command()
    claim = self.act('claim', command_id=key)
    self.assertEqual(claim['steps'], [dict(n=1, op='look', args={})])
    self.assertEqual(claim['deadline'], self.app.now()+screen.COMMAND_TTL)
    old_load, self.load = self.load, 'second-document'
    resumed = self.status()
    self.assertNotIn('command_id', resumed)
    self.assertTrue(resumed['session']['must_reobserve'])
    self.assertEqual(f.result(1)['status'], 'unknown')
    self.act('ack', 409, command_id=key, status='ok', page={'at': 'agents'})
    self.assertNotIn('session', self.status(load=old_load))
    f, key = self.command()
    self.act('claim', 409, command_id=key)
    self.epoch = resumed['session']['grant_epoch']
    for bad in (True, None, 1.0, '2'):
      self.act('claim', 409, grant_epoch=bad, command_id=key)
    self.act('claim', command_id=key)
    self.act('ack', 409, grant_epoch=self.epoch-1, command_id=key, status='ok')
    self.act('ack', 422, command_id=key, n=2, status='ok')
    self.act('ack', command_id=key, status='ok', page={'at': 'projects'})
    self.assertEqual(f.result(1), {'at': 'projects'})
    self.act('stop')
    self.restart()
    self.assertIsNone(self.screen.active)

  def test_disk_backup_restore_and_flag_rollback(self):
    self.start(duration_sec=3600)
    self.assertEqual(self.status()['duration_sec'], 3600)
    self.read()
    s = self.screen.active
    with tempfile.TemporaryDirectory() as tmp:
      snap = Path(tmp) / 'backup'
      restored = Path(tmp) / 'restored' / 'lyra.sqlite'
      self.assertEqual(backup.backup(self.app.settings.db_path, snap)['rows']['screen_leases'], 1)
      self.assertEqual(backup.restore(snap, restored)['rows']['screen_leases'], 1)
      # Use an independent SQLite connection. No live clock, command or DOM state is copied.
      app = copy.copy(self.app)
      app.settings = copy.copy(self.app.settings)
      with closing(db.Database(restored)) as app.db:
        fresh = screen.Screen(app)
        self.assertTrue(fresh.active.lease.restarting)
        self.assertIsNone(fresh.active.full.cid)
        self.assertIsNone(fresh.active.full.snapshot)
        self.assertFalse(fresh.contributions)
        info = fresh.browser(s.auth, 'status', dict(tab_id=s.tab, load_id=self.load))['session']
        self.assertTrue(info['must_reobserve'])
        self.assertEqual(info['until'], s.until)
        app.settings.screen_control_v2 = False
        self.assertIsNone(screen.Screen(app).active)
        app.settings.screen_control_v2 = True
        self.assertIsNone(screen.Screen(app).active)
      export = Path(tmp) / 'export.json'
      with closing(sqlite3.connect(restored)) as c:
        self.assertFalse(c.execute("SELECT 1 FROM screen_leases").fetchone())
      # The original backup still has a lease, so downgrade must preserve it privately.
      rollback_path = Path(tmp) / 'rollback' / 'lyra.sqlite'
      backup.restore(snap, rollback_path)
      as_v79(rollback_path)
      with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        self.assertEqual(rollback.main([str(rollback_path), '--yes']), 2)
        self.assertEqual(rollback.main([str(rollback_path), '--yes', '--force', '--export', str(export)]), 0)
      saved = export.read_text('utf8')
      self.assertNotIn(self.load, saved)
      self.assertNotIn(self.draft['text'], saved)
      self.assertEqual(json.loads(saved)['screen_leases'][0]['agent_id'], self.pid)

  def test_bootstrap_passive_status_and_elsewhere_stop(self):
    for suffix in ('', '?compact=1'):
      self.assertTrue(self.api(self.own, 'GET', 'board'+suffix)['settings']['screen_live'])
    self.assertTrue(self.api(self.own, 'GET', 'bootstrap')['board']['settings']['screen_live'])
    guest = self.guest('Reader')
    self.assertNotIn('screen_live', self.api(guest, 'GET', 'board')['settings'])
    self.api(guest, 'GET', 'screen?tab_id=' + guide.TAB + '&load_id=test', None, 403)
    grant = self.start()
    auth = self.screen.active.auth
    def seen():
      return tuple(self.app.db.one('SELECT last_seen_at,expires_at FROM web_sessions WHERE id_hash=?', (auth,)))
    before = seen()
    self.clock.advance(180)
    self.status()
    self.assertEqual(seen(), before)
    other = self.owner()
    f, key = self.command()
    for who, tab in ((self.own, guide.OTHER), (other, guide.TAB)):
      there = self.status(who, tab)
      self.assertEqual(there['elsewhere'], dict(session_id=grant['id'], agent=grant['agent'], until=grant['until']))
      for name in ('session', 'command_id', 'command_action'):
        self.assertNotIn(name, there)
      self.act('claim', 409, who=who, tab_id=tab, command_id=key)
      self.act('activity', 409, who=who, tab_id=tab)
      self.act('stop', 409, who=who, tab_id=tab, session_id='wrong')
    self.assertTrue(self.act('stop', who=other, tab_id=guide.OTHER)['stopped'])
    self.assertEqual(f.result(1)['status'], 'unknown')
    self.assertFalse(self.app.db.one('SELECT * FROM screen_leases'))

  def test_proposal_hint_survives_unified_consent(self):
    self.start()
    seq = self.screen.seq
    draft = self.propose()
    hints = self.screen.since(seq, self.screen.active.auth)[1]
    self.assertEqual(hints, [('screen_session', dict(tab_id=guide.TAB, session_id=self.session,
        conversation_id=self.cid, draft_id=draft['id'], version=1, grant_epoch=self.epoch))])
    self.assertEqual(self.screen.since(seq, 'another-owner-session')[1], [])

  def test_placement_requires_fresh_look_after_reload_and_restart(self):
    self.start()
    auth = self.screen.active.auth

    def queued():
      return [data for name, data in self.screen.since(0, auth)[1]
              if name == 'screen_session' and 'draft_id' in data]

    draft = self.propose()
    self.assertEqual(len(queued()), 1)
    for restart in (False, True):
      prior = self.epoch
      if restart:
        self.restart()
        draft = self.propose(if_version=draft['version'])
        self.assertEqual(queued(), [])
      else:
        self.load = 'next-document'
      session = self.status()['session']
      self.epoch = session['grant_epoch']
      self.assertEqual(self.epoch, prior + 1)
      self.assertTrue(session['must_reobserve'])
      self.assertEqual(queued(), [])  # even a lagging SSE reader cannot replay the old hint
      draft = self.propose(if_version=draft['version'], text='Manual revision')
      self.assertEqual(self.current()['text'], 'Manual revision')
      self.assertEqual(queued(), [])
      future, key = self.command()
      self.act('claim', command_id=key)
      self.act('ack', command_id=key, status='blocked', reason='protected')
      self.assertEqual(future.result(1)['blocked_reason'], 'protected')
      draft = self.propose(if_version=draft['version'])
      self.assertEqual(queued(), [])
      self.api(self.own, 'POST', self.chat + '/messages', dict(body='Private proposal',
               based_on_draft_id=draft['id'], based_on_draft_version=draft['version']))
      self.assertIsNone(self.current())
      draft = self.propose()
      self.assertEqual(queued(), [])
      future, key = self.command()
      self.act('claim', command_id=key)
      self.act('ack', command_id=key, status='ok', page={'at': 'private'})
      self.assertEqual(future.result(1), {'at': 'private'})
      self.assertEqual(queued(), [])  # look does not auto-place a manual-only draft
      draft = self.propose(if_version=draft['version'])
      self.assertEqual([(h['draft_id'], h['version'], h['grant_epoch']) for h in queued()],
                       [(draft['id'], draft['version'], self.epoch)])

  def test_delayed_proposal_cannot_cross_load_or_observation(self):
    self.start()
    # Pause after the draft commits but before the broker gets its notification.
    with patch.object(self.screen, 'proposal') as notify:
      draft = self.propose()
      notify.assert_called_once()
    self.load = 'replacement-document'
    self.epoch = self.status()['session']['grant_epoch']
    with patch.object(self.screen, 'proposal') as withheld:
      self.propose(if_version=draft['version'])
    future, key = self.command()
    self.act('claim', command_id=key)
    self.act('ack', command_id=key, status='ok', page={'at': 'projects'})
    self.assertEqual(future.result(1), {'at': 'projects'})
    for delayed in (notify, withheld):
      for call in delayed.call_args_list:
        self.screen.proposal(*call.args, **call.kwargs)
    self.assertFalse(self.status()['session']['must_reobserve'])
    self.assertFalse(any('draft_id' in h for _, h in self.screen.since(0, self.screen.active.auth)[1]))
    self.assertEqual(self.current()['version'], 2)

  def test_legacy_switch_does_not_expose_new_actions(self):
    self.app.settings.screen_control_v2 = False
    self.restart()
    self.api(self.author, 'POST', 'screen/tool', dict(action='discover'), 404)
    self.assertNotIn('screen_control_v2', self.status())
    self.assertNotIn('screen_live', self.api(self.own, 'GET', 'board')['settings'])
    self.assertEqual(self.tool('discover')['error'], 'invalid_params')
    self.act('start', 422, mode='unified', agent_id=self.pid)

  def test_duration_idle_and_revocation(self):
    self.start(duration_sec=7200)
    self.clock.advance(899)
    self.probe()
    self.clock.advance(1)
    self.restart()
    self.assertIsNone(self.screen.active)
    self.assertEqual(self.history()[0]['reason'], 'idle')
    self.start(duration_sec=900)
    self.clock.advance(890)
    self.act('activity')
    self.clock.advance(10)
    self.check_gate('look','inactive')
    self.assertEqual(self.history()[0]['reason'], 'expired')
    self.start()
    self.app.set_senator(self.pid, False)
    self.assertFalse(self.app.db.one('SELECT * FROM screen_leases'))

  def test_discovery_and_execution_share_page_reasons_without_latching(self):
    self.start()
    self.read()
    self.assertEqual(set(self.probe()['operations']), set(screen.ops.OPS))
    for name in ('pause', 'resume', 'share', 'unshare'):
      self.act(name, 409)
    for reason, (clears, fix) in screen.ops.PAGE_REASONS.items():
      info = self.probe('look', look=reason)['operations']['look']
      self.assertFalse(info['usable_now'])
      self.assertEqual((info['blocked_reason'], info['clears'], info.get('fix_step')), (reason, clears, fix))
      f, key = self.command()
      self.act('claim', command_id=key)
      answer = self.act('ack', command_id=key, status='blocked', reason=reason)
      self.assertEqual(answer, {'now': self.app.now(), 'next': False})
      actual = f.result(1)
      for field in ('available', 'granted', 'usable_now', 'blocked_reason', 'clears', 'fix_step'):
        self.assertEqual(actual.get(field), info.get(field))
    self.assertTrue(self.probe('look')['operations']['look']['usable_now'])
    state = self.probe(show='owner_dialog', composer_edit='owner_writing')['operations']
    for op in ('show', 'go', 'run'):
      self.assertEqual(state[op]['blocked_reason'], 'owner_dialog')
    self.assertEqual(state['composer_edit']['blocked_reason'], 'owner_writing')
    self.assertTrue(state['composer_read']['usable_now'])
    f, key = self.command(action='composer_edit', conversation_id=self.cid, rev=self.screen.active.full.rev,
                          old_text='review', new_text='tomorrow')
    self.act('claim', command_id=key, status='blocked', reason='owner_writing')
    self.assertEqual(f.result(1)['blocked_reason'], 'owner_writing')
    self.assertNotIn('paused', self.status()['session'])
    self.assertTrue(self.probe('composer_edit')['operations']['composer_edit']['usable_now'])

  def test_discovery_rejects_unrequested_ops_and_free_text(self):
    self.start()
    f, key = self.command(action='discover', op='show')
    self.assertEqual(self.act('claim', command_id=key)['ops'], ['show'])
    self.check_gate('go', 'command_pending')
    for bad in ({}, {'show': 'private text'}, {'show': []}, {'show': None, 'extra': None}):
      self.act('ack', 422, command_id=key, ops=bad)
    self.act('ack', command_id=key, ops={'show': 'hidden'})
    self.assertEqual(f.result(1)['operations']['show']['blocked_reason'], 'hidden')
    self.assertNotIn('private text', str(self.history()))
    self.assertNotIn('private text', str(self.screen.pokes))

  def test_unarmed_draft_claim_and_revalidation(self):
    self.start()
    self.check_gate('composer_edit', 'read_required')
    f, key = self.command(action='composer_read', conversation_id=self.cid+100)
    self.act('claim', command_id=key, **self.guard)
    self.assertEqual(f.result(1)['blocked_reason'], 'chat_not_open')
    f, key = self.command(action='composer_read')
    self.act('claim', command_id=key, **dict(self.guard, composing=True))
    self.assertEqual(f.result(1)['blocked_reason'], 'owner_active')
    self.assertIn('live_edit_id', self.edit())
    snap = self.read()
    changed = dict(self.draft, text='Different')
    f, key = self.command(action='composer_edit', conversation_id=self.cid, rev=snap['rev'],
                          old_text='review', new_text='tomorrow')
    self.act('claim', command_id=key, composer=changed, **self.guard)
    self.assertEqual(f.result(1)['blocked_reason'], 'target_changed')
    f, key = self.command(action='composer_read')
    self.act('claim', command_id=key, **self.guard)
    self.act('ack', command_id=key, status='ok', composer=self.draft, **dict(self.guard, conversation_id=self.cid+1))
    self.assertEqual(f.result(1)['blocked_reason'], 'chat_not_open')
    f, key = self.command(action='composer_read')
    self.act('claim', command_id=key, **self.guard)
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET mcp_read_all=1 WHERE id=?", (self.pid,))
      c.execute("DELETE FROM project_members WHERE project_id=? AND principal_id=?", (self.project['id'], self.pid))
    self.act('ack', command_id=key, status='ok', composer=self.draft, **self.guard)
    self.assertEqual(f.result(1)['blocked_reason'], 'unavailable')
    f, key = self.command(action='composer_read')
    self.act('claim', command_id=key, **self.guard)
    self.assertEqual(f.result(1)['blocked_reason'], 'unavailable')
    self.assertNotIn(self.draft['text'], str(self.history()))

  def test_only_owner_can_credit_the_edit_once_after_stop(self):
    self.start()
    send = self.chat + '/messages'
    self.read()
    self.assertFalse(self.api(self.own, 'POST', send, dict(body='Read only'))['message'].get('draft_attribution'))
    first = self.edit()['live_edit_id']
    second = self.edit()['live_edit_id']
    self.act('stop')
    self.act('undo', conversation_id=self.cid, live_edit_id=second)
    self.api(self.own, 'POST', send, dict(body='Undone', live_edit_id=second), 409)
    self.api(self.owner(), 'POST', send, dict(body='Other session', live_edit_id=first), 409)
    sent = self.api(self.own, 'POST', send, dict(body='Edited later', live_edit_id=first))['message']
    self.assertEqual(sent['draft_attribution']['kind'], 'drafted_with')
    self.api(self.own, 'POST', send, dict(body='Reuse', live_edit_id=first), 409)
    self.assertNotIn(self.draft['text'], str(self.history()))

  def test_one_step_run_alias_rate_and_stop(self):
    self.start()
    future,key = self.command(action='run', op='go', target=dict(kind='chat', conversation_id=self.cid))
    claim = self.act('claim', command_id=key)
    self.assertEqual(claim['steps'], [dict(n=1, op='show', args=dict(kind='chat', conversation_id=self.cid))])
    self.act('ack', command_id=key, status='ok', page=dict(at='chat', conversation_id=self.cid))
    self.assertEqual(future.result(1)['status'], 'ok')
    self.check_gate('show', 'rate_limited')
    self.check_gate('run', 'rate_limited')
    self.clock.advance(1)
    self.check_gate('go', None)
    self.assertEqual(self.tool('stop')['status'], 'stopped')
    self.assertIsNone(self.screen.active)

  def deck(self):
    mid = self.api(self.author, 'POST', self.chat + '/widgets', dict(
      html='<b>Overview</b>', mode='live', title='Outline', summary='Ready'), 201)['message']['id']
    sha = self.app.db.one('SELECT bundle_sha256 FROM widget_states WHERE message_id=?', (mid,))[0]
    frame = dict(conv_id=self.cid, msg_id=mid, bundle_sha256=sha, frame_gen=2, local_files=False,
                 views=['v1', 'S2', 'S2T1', 'fig-1'])
    return dict(at='widget', message_id=mid, frame=frame, protected=False,
                elements=[dict(id='S2T1', box=[.1, .2, .2, .2], state='active')])

  def observe(self, page):
    f, key = self.command()
    self.act('claim', command_id=key, step_ack=True)
    self.act('ack', command_id=key, status='ok', page=page)
    return f.result(1)

  def test_deck_walk_returns_one_step_per_ack_and_final_scene(self):
    page = self.deck()
    mid = page['message_id']
    self.start()
    steps = [dict(op='go', target=dict(kind='widget', message_id=mid)),
             dict(op='widget_nav', widget=dict(conv_id=self.cid, msg_id=mid, view_id='S2T1', verb='go')),
             dict(op='arrange', panel='sidebar', state='closed'),
             dict(op='draw', mark=dict(kind='highlight', anchor='S2T1')),
             dict(op='look')]
    seq = dict(action='run', steps=steps, run_id='walk')
    f, key = self.command(**seq)
    cmd = self.act('claim', command_id=key, page=dict(at='projects'))
    self.assertEqual(cmd['deadline'], self.app.now() + 20)
    self.assertEqual(self.tool(**seq)['status'], 'pending')
    self.act('ack', 422, command_id=key, n=2, status='ok', page=page)
    self.act('claim', 409, command_id=key)
    for n, op in enumerate(('show', 'widget_nav', 'arrange', 'draw', 'look'), 1):
      step, = cmd['steps']
      self.assertEqual((step['op'], step['n']), (op, n))
      if n == 2:
        self.assertEqual(step['args']['widget'], dict(steps[1]['widget'], frame_gen=2,
                                                      bundle_sha256=page['frame']['bundle_sha256']))
      if n == 4:
        self.assertEqual(step['args']['agent_id'], self.pid)
        mark = step['args']['mark_id']
      cmd = self.act('ack', command_id=key, n=n, status='ok', page=page)
    self.assertFalse(cmd['next'])
    result = f.result(1)
    self.assertEqual(result['status'], 'ok')
    self.assertEqual(result['results'][3]['mark_id'], mark)
    self.assertEqual(result['scene']['elements'][0]['label'], 'S2T1')
    self.assertEqual(len(self.screen.active.shows), 1)
    replay = self.api(self.author, 'POST', 'screen/tool', seq)
    self.assertTrue(replay['replay'])
    self.assertEqual(replay['results'], result['results'])
    self.api(self.author, 'POST', 'screen/tool', dict(seq, steps=[dict(op='look')]), 409)
    self.assertNotIn('command_id', self.status())
    self.clock.advance(1)
    f, key = self.command(action='run', run_id='remove', steps=[
      dict(op='clear_mark', mark_id=mark), dict(op='clear_all')])
    self.assertEqual(self.act('claim', command_id=key, step_ack=True)['steps'][0]['args'], {'mark_id': mark})
    step, = self.act('ack', n=1, command_id=key, status='ok', page=page)['steps']
    self.assertEqual(step, {'op': 'clear_all', 'n': 2, 'args': {}})
    self.act('ack', n=2, command_id=key, status='ok', page=page)
    self.assertEqual(f.result(1)['status'], 'ok')

  # Task #566. Observe both sides of each screen command through MCP and the Owner API.
  def chalk_commands(self, **request):
    page = dict(at='chat', conversation_id=self.cid, protected=False)
    future, key = self.command(**request)
    cmd = self.act('claim', command_id=key, page=page, step_ack=True)
    issued = []
    while cmd['next']:
      step, = cmd['steps']
      issued.append(step['args'])
      cmd = self.act('ack', command_id=key, n=step['n'], status='ok', page=page)
    result = future.result(1)
    self.assertEqual(result['status'], 'ok')
    self.assertEqual(len(result['results']), len(issued))
    for args, row in zip(issued, result['results']):
      if row['op'] == 'draw':
        self.assertEqual(args['agent_id'], self.pid)
        self.assertEqual(row['mark_id'], args['mark_id'])
        self.assertEqual(row['group_id'], args['group_id'])
    self.clock.advance(1)
    return issued, result

  def test_chalk_run_inherits_splits_and_replays_groups(self):
    self.start()
    stroke = dict(kind='freehand', points=[[.1, .1], [.1, .3]])
    steps = [dict(op='draw', mark=stroke) for _ in range(4)]
    steps.extend([dict(op='draw', mark=dict(kind='arrow', points=[[0, 0], [.1, .1], [.2, .2]], group='note.2')),
                  dict(op='draw', mark=dict(kind='callout', at=[.2, .2], text='Read here', group='note.2'))])
    seq = dict(action='run', run_id='letters', steps=steps)
    issued, result = self.chalk_commands(**seq)
    self.assertEqual([a['group_id'] for a in issued], ['letters'] * 4 + ['note.2'] * 2)
    self.assertEqual(len({a['mark_id'] for a in issued}), 6)
    self.assertEqual(self.tool(**seq)['results'], result['results'])
    steps[-1]['mark']['group'] = 'other'
    self.api(self.author, 'POST', 'screen/tool', seq, 409)
    mark_id = issued[0]['mark_id']
    remove, _ = self.chalk_commands(action='run', run_id='remove', steps=[
      dict(op='clear_mark', mark_id=item) for item in (mark_id, 'letters', 'note.2')])
    self.assertEqual(remove, [dict(mark_id=mark_id), dict(mark_id='letters'), dict(mark_id='note.2')])

  def test_chalk_standalone_and_named_groups_across_calls(self):
    self.start()
    mark = dict(kind='box', box=[.1, .2, .3, .4])
    (one,), result = self.chalk_commands(action='draw', mark=mark)
    replay = self.tool('run', run_id=result['run_id'], steps=[dict(op='draw', mark=mark)])
    self.assertTrue(replay['replay'])
    self.assertEqual(replay['results'], result['results'])
    (two,), _ = self.chalk_commands(action='run', op='draw', mark=mark)
    self.assertNotEqual(one['mark_id'], two['mark_id'])
    for args in (one, two):
      self.assertEqual(args['group_id'], args['mark_id'])
    rid = 'r' * 64
    (single,), _ = self.chalk_commands(action='run', run_id=rid, steps=[dict(op='draw', mark=mark)])
    self.assertEqual(single['group_id'], rid)
    group = 'Az_9.-' + 'x' * 26
    (a,), _ = self.chalk_commands(action='draw', mark=dict(mark, group=group))
    (b,), _ = self.chalk_commands(action='run', run_id='later', steps=[dict(op='draw', mark=dict(mark, group=group))])
    self.assertEqual((a['group_id'], b['group_id']), (group, group))
    self.assertNotEqual(a['mark_id'], b['mark_id'])
    for item in (rid, group, b['mark_id']):
      removed, _ = self.chalk_commands(action='clear_mark', mark_id=item)
      self.assertEqual(removed, [dict(mark_id=item)])

  def test_chalk_discovery_and_strict_group_validation(self):
    def discover(op):
      return self.tool('discover', op=op)['operations'][op]

    draw = discover('draw')
    mark = draw['schema']['properties']['mark']
    group = mark['properties']['group']
    self.assertNotIn('group', mark['required'])
    self.assertEqual(group['type'], 'string')
    self.assertRegex('a.b_C-0', group['pattern'])
    self.assertNotRegex('a'*33, group['pattern'])
    step = discover('run')['schema']['properties']['steps']['items']['properties']
    self.assertEqual(step['mark'], mark)
    clear = discover('clear_mark')
    self.assertIn('group_id', clear['description'])
    self.assertRegex('a.b', clear['schema']['properties']['mark_id']['pattern'])
    self.assertEqual(db.SCHEMA_VERSION, 80)
    mark = dict(kind='highlight', box=[0, 0, .3, .3])
    for bad in (None, True, 42, [], {}, '', 'x'*33, 'two words', 'a/b', 'a\n', '<b>', '\u00e9'):
      spec = dict(mark, group=bad)
      self.api(self.author, 'POST', 'screen/tool', dict(action='draw', mark=spec), 422)
      self.api(self.author, 'POST', 'screen/tool', dict(action='run', run_id='bad',
               steps=[dict(op='look'), dict(op='draw', mark=spec)]), 422)
    for bad in ('a.' + 'b'*31, 'a'*65, 'a/b', 'a\n'):
      self.api(self.author, 'POST', 'screen/tool', dict(action='clear_mark', mark_id=bad), 422)
    self.api(self.author, 'POST', 'screen/tool', dict(action='run', run_id='a.b', steps=[dict(op='look')]), 422)
    self.api(self.author, 'POST', 'screen/tool', dict(action='draw', mark=dict(mark, group_id='fake')), 422)

  def test_run_bounds_rate_and_malformed_vectors(self):
    self.start()
    self.assertEqual(self.probe('run')['limits']['steps'], 20)
    a = [.1, .2]
    for mark in [dict(kind='circle', box=[.1, .2, .3, .4]), dict(kind='arrow', points=[a]*3),
                 dict(kind='freehand', points=[a]*128), dict(kind='callout', text='Read this', at=a)]:
      self.assertTrue(screen.ops.vectors.vector(mark))
    for mark in [dict(kind='svg'), dict(kind='freehand', points=[a]*129),
                 dict(kind='box', box=[.9, .2, .5, .3]), dict(kind='arrow', points=[a]*2),
                 dict(kind='circle', anchor='body'), dict(kind='callout', at=a, text='<svg/>'),
                 dict(kind='callout', at=a, text='a\nb'), dict(kind='box', anchor='w:9', html='raw'),
                 dict(kind='highlight', box=[True, 0, 0, 0]), dict(kind='freehand', points=[[0, 1], [0, -1]])]:
      self.api(self.author, 'POST', 'screen/tool', dict(action='draw', mark=mark), 422)
    for steps in [[], [dict(op='look')]*21, [dict(op='stop')], [dict(op='run')],
                  [dict(op='show', target={'kind': 'task'}, extra='x')],
                  [dict(op='look'), dict(op='composer_read')], [dict(op='widget_action')]]:
      self.api(self.author, 'POST', 'screen/tool', dict(action='run', run_id='bad', steps=steps), 422)
    self.api(self.author, 'POST', 'screen/tool', dict(action='run', steps=[dict(op='look')]), 422)
    self.assertNotIn('command_id', self.status())
    f, key = self.command(action='run', run_id='limit', steps=[dict(op='look')]*20)
    self.act('claim', command_id=key, step_ack=True)
    for n in range(1, 21):
      out = self.act('ack', command_id=key, n=n, status='ok', page=dict(at='projects'))
      self.assertEqual(out['next'], n < 20)
    self.assertEqual(len(f.result(1)['results']), 20)
    self.assertEqual(self.tool('run', run_id='next', steps=[dict(op='look')])['status'], 'rate_limited')

  def test_interrupt_restart_and_timeout_cannot_continue_a_run(self):
    self.start()
    seq = dict(action='run', run_id='once', steps=[dict(op='look'), dict(op='clear_all')])
    f, key = self.command(**seq)
    self.act('claim', command_id=key, step_ack=True)
    self.act('activity', interrupt=True, command_id=key, grant_epoch=self.epoch)
    answer = self.act('ack', command_id=key, n=1, status='ok', page=dict(at='agents'))
    self.assertFalse(answer['next'])
    out = f.result(1)
    self.assertEqual((out['status'], len(out['results'])), ('interrupted', 1))
    self.assertTrue(self.status()['session']['must_reobserve'])
    self.assertEqual(self.tool('clear_all')['status'], 'must_reobserve')
    self.observe(dict(at='agents'))
    self.clock.advance(1)
    seq['run_id'] = 'reload'
    f, key = self.command(**seq)
    self.act('claim', command_id=key, step_ack=True)
    self.load = 'second-document'
    self.epoch = self.status()['session']['grant_epoch']
    self.assertEqual(f.result(1)['status'], 'unknown')
    self.act('ack', 409, command_id=key, n=1, status='ok')
    self.restart()
    sess = self.status()['session']
    self.assertTrue(sess['must_reobserve'])
    self.epoch = sess['grant_epoch']
    self.observe(dict(at='agents'))
    self.assertEqual(self.tool(**seq), dict(run_id='reload', status='unknown', replay=True))
    f, key = self.command(**dict(seq, run_id='timeout'))
    self.act('claim', command_id=key, step_ack=True)
    self.clock.advance(21)
    self.act('ack', 409, command_id=key, status='ok', n=1)
    self.assertEqual(f.result(1)['status'], 'unknown')
    self.assertTrue(self.status()['session']['must_reobserve'])
    self.act('stop')
    self.assertFalse(self.app.db.one("SELECT 1 FROM meta WHERE key GLOB 'screen_run:*'"))

  def test_solo_data_cas(self):
    self.start()
    rev = self.read()['data_rev']
    edit = dict(op='composer_edit', conversation_id=self.cid, expected_rev=rev,
                old_text='review', new_text='tomorrow')
    self.assertEqual(self.tool('run', run_id='wrong', steps=[dict(edit, expected_rev=rev-1)])['blocked_reason'],
                     'target_changed')
    f, key = self.command(action='run', run_id='edit', steps=[edit])
    claim = self.act('claim', command_id=key, composer=self.draft, **self.guard)
    self.assertEqual(claim['target']['rev'], 7)
    self.act('ack', command_id=key, status='ok', composer=dict(self.draft, text='Notes for tomorrow', rev=8),
             **self.guard)
    result = f.result(1)
    self.assertEqual(result['data_rev'], rev+1)
    self.assertEqual(result['results'][0]['status'], 'ok')
    self.assertNotIn('tomorrow', str(self.history()))
    self.assertTrue(self.tool('run', run_id='edit', steps=[edit])['replay'])

  def test_scene_never_echoes_tab_labels_or_protected_ids(self):
    self.start()
    mid = self.api(self.author, 'POST', self.chat + '/messages', dict(body='Public summary'))['message']['id']
    with self.app.db.tx() as c:
      card = self.app._queue_screen_notice(c, self.app._principal(c, 1), to=self.pid, body='secret', now=self.app.now())
      decision = c.execute("INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                           "VALUES(?,?,?,?,'queue',0,'delivered',?)", (self.cid, self.pid, 1,
                           '\x60\x60\x60lyra-questions\n{}\n\x60\x60\x60', self.app.now())).lastrowid
    element = dict(id=f'm:{mid}', label='sensitive', box=[0, .1, .2, .2])
    page = dict(at='chat', conversation_id=self.cid, message_ids=[mid, card, decision],
                elements=[element, dict(element, id='credentials'), dict(element, id=f'm:{decision}'),
                          dict(element, id='settings'), dict(element, id=f'm:{card}')])
    out = self.observe(page)
    self.assertEqual(out['message_ids'], [mid])
    self.assertEqual(out['elements'], [dict(element, label='Public summary')])
    for at in ('credentials', 'admin', 'settings', 'decision_card', 'human_dm', 'agent_guest'):
      self.assertEqual(self.observe(dict(page, at=at)), {'at': 'private'})
    self.assertEqual(self.observe(dict(at='message', message_id=decision)), {'at': 'private'})
    self.assertEqual(self.observe(dict(at='message', message_id=card)), {'at': 'private'})
    self.assertEqual(self.observe(dict(page, protected=True)), {'at': 'private'})
    day = '2028-02-29'
    def event(**fields):
      return self.api(self.own, 'POST', 'calendar/entries', dict(title='Notes', day_date=day, **fields), 201)['entry']
    parent = event(start_minute=600, end_minute=720, locked=False)
    part = event(parent_id=parent['id'], start_minute=610, end_minute=625, locked=False)
    page = dict(at='calendar', day=day, entry_id=part['id'], elements=[dict(element, id=f"e:{part['id']}")])
    self.assertEqual(self.observe(page)['elements'][0]['label'], 'Notes')
    self.api(self.own, 'PATCH', f"calendar/entries/{parent['id']}", dict(action='lock', expected_version=1))
    self.assertEqual(self.observe(page), {'at': 'private'})
    f, key = self.command(action='draw', mark=dict(kind='box', box=[.05, .1, .2, .3]))
    self.assertFalse(self.act('claim', command_id=key, page=page)['next'])
    self.assertEqual(f.result(1)['blocked_reason'], 'unavailable')

  def test_frame_is_closed_and_hot_reload_stops_next_step(self):
    page = self.deck()
    frame = page['frame']
    widget = {k: frame[k] for k in ('conv_id', 'msg_id', 'frame_gen', 'bundle_sha256')}
    widget.update(verb='go', view_id='S2T1')
    self.start()
    for bad in [dict(widget, url='other'), dict(widget, verb='click'), dict(widget, view_id='button'),
                dict(widget, view_id='S2T1', payload={'text': 'x'}), dict(widget, view_id='x.y')]:
      self.api(self.author, 'POST', 'screen/tool', dict(action='widget_nav', widget=bad), 422)
    hidden = self.observe(dict(page, frame=dict(frame, local_files=True, names=['private file'])))
    self.assertEqual(hidden['frame']['views'], ['v1'])
    self.assertEqual(hidden['elements'], [])
    self.assertNotIn('private file', str(hidden))
    self.assertFalse(self.observe(dict(page, frame=dict(frame, views=['v1']*10000)))['frame']['views'])
    f, key = self.command(action='widget_nav', widget=dict(widget, frame_gen=1))
    self.act('claim', command_id=key, page=page)
    self.assertEqual(f.result(1)['blocked_reason'], 'stale')
    self.clock.advance(1)
    f, key = self.command(action='run', run_id='hot', steps=[dict(op='widget_nav', widget=widget), dict(op='look')])
    self.act('claim', command_id=key, page=page)
    self.assertFalse(self.act('ack', n=1, command_id=key, status='ok',
                              page=dict(page, frame=dict(frame, frame_gen=3)))['next'])
    self.assertEqual(f.result(1)['blocked_reason'], 'stale')
    self.guest('visitor')
    with self.app.db.tx() as c:
      guest_id = c.execute('SELECT principal_id FROM users WHERE username=?', (f'visitor{self.seq}',)).fetchone()[0]
      c.execute('UPDATE widget_states SET author_principal_id=? WHERE message_id=?', (guest_id, page['message_id']))
    self.assertEqual(self.observe(page), {'at': 'private'})
    self.clock.advance(1)
    self.assertEqual(self.tool('go', target=dict(kind='widget', message_id=page['message_id']))['blocked_reason'],
                     'unavailable')

  def test_unconfirmed_notices_stay_out_of_work(self):
    self.tool('ask')
    self.act('decline', request_id=self.status()['ask']['id'])
    claim = self.claim(self.author)
    self.assertFalse(self.app.principal_work(self.pid)['delivering'])
    self.api(self.author, 'POST', f"deliveries/{claim['lease_id']}/unconfirmed", {'reason': 'offline'})
    self.assertFalse(self.app.principal_work(self.pid)['delivering'])
    self.assertEqual(self.app.waiting_counts(self.pid)['unconfirmed'], 0)
    self.assertNotIn(self.pid, self.app.waiting_counts_map())

  def region(self):
    import base64
    try:
      from PIL import Image
    except ImportError:
      self.skipTest('Region delivery requires Pillow')
    buf = io.BytesIO()
    Image.new('RGB', (48, 32), 'orange').save(buf, format='PNG')
    return dict(grant_epoch=self.epoch, owner_draw=True, bounds=[.1, .2, .3, .4],
                viewport=[160, 80], excluded=[[0, 0, 1, .1]], page=self.deck(),
                path=['S2', 'S2T1'], quote='Example fragment', image_b64=base64.b64encode(buf.getvalue()).decode())

  def test_capture_private_image_and_selected_semantics(self):
    import hashlib
    self.start()
    payload = self.region()
    other = self.agent(self.own, f'topaz{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    self.assertTrue(self.act('capture', **payload)['queued'])
    self.assertIsNone(self.claim(other)['message'])
    claim = self.claim(self.author)
    msg = claim['message']
    self.assertEqual(msg['sender']['kind'], 'owner')
    ctx = json.loads(msg['body'].splitlines()[-1])
    self.assertEqual(ctx['path'], payload['path'])
    self.assertEqual(ctx['bounds'], payload['bounds'])
    self.assertEqual(ctx['elements'], ['S2T1'])
    self.assertEqual(ctx['quote'], payload['quote'])
    att, = msg['attachments']
    url = f"/api/v1/attachments/{att['id']}"
    for who in (self.own, other):
      self.assertEqual(who.call('GET', url)[0], 404)
    self.assertEqual(self.author.call('GET', url + '?thumb=1')[0], 404)
    # Legatus ACKs before fetching attachments for the prompt.
    self.api(self.author, 'POST', f"deliveries/{claim['lease_id']}/delivered", {})
    code, data = self.author.call('GET', url)
    self.assertEqual(code, 200, data if code != 200 else None)
    self.assertIn('no-store', self.author.last_headers['Cache-Control'])
    self.assertEqual(hashlib.sha256(data).hexdigest(), att['sha256'])
    self.assertEqual(len(data), att['size_bytes'])
    self.assertFalse(self.app.db.one('SELECT 1 FROM attachments WHERE id=?', (att['id'],)))
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (msg['id'],))[0], '')
    self.assertFalse(self.app.db.one("SELECT 1 FROM meta WHERE instr(value,?)", (payload['quote'],)))
    self.assertNotIn(payload['quote'], str(self.history()))
    self.act('stop')
    self.assertEqual(self.author.call('GET', url)[0], 404)

  def test_capture_requires_owner_and_matching_grant_and_fails_closed(self):
    self.start()
    data = self.region()
    page = data['page']
    self.assertIn(self.author.call('POST', '/api/v1/screen/capture', dict(data, session_id=self.session,
                                                                         tab_id=guide.TAB))[0], (401, 403))
    for bad in (dict(grant_epoch=self.epoch+1), dict(tab_id=guide.OTHER), dict(session_id='stale')):
      self.act('capture', 409, **dict(data, **bad))
    for bad in (dict(page=dict(page, at='credentials')), dict(page=dict(page, protected=True)),
                dict(page=dict(page, frame=dict(page['frame'], local_files=True))),
                dict(page=dict(page, elements=page['elements']+[dict(id='admin', box=[0, 0, .2, .1])])),
                dict(excluded=[]), dict(excluded=[[.2, .3, .2, .2]]), dict(owner_draw=False),
                dict(path=['S9']), dict(image_b64='PHN2Zy8+'), dict(bounds=[0, 0, 1, 1]),
                dict(viewport=[200, 200]), dict(quote='<img>'), dict(quote='x'*481)):
      self.assertEqual(self.act('capture', 422, **dict(data, **bad))['error'], 'region_unavailable')
    self.assertIsNone(self.claim(self.author)['message'])
    self.act('capture', **data)
    self.restart()
    self.assertIsNone(self.claim(self.author)['message'])
    self.act('capture', 409, **data)  # Restarted, no page attached yet.
    session = self.status()['session']
    self.assertTrue(session['must_reobserve'])
    self.assertGreater(session['grant_epoch'], self.epoch)
    self.act('capture', 409, **data)
    self.assertTrue(self.act('capture', **dict(data, grant_epoch=session['grant_epoch']))['queued'])

  def test_owner_capture_after_interrupt_does_not_restore_agent_controls(self):
    self.start()
    data = self.region()
    f, key = self.command(action='run', run_id='drawing', steps=[dict(op='look'), dict(op='clear_all')])
    self.act('claim', command_id=key, page=data['page'])
    self.act('activity', interrupt=True, command_id=key, grant_epoch=self.epoch)
    ack = self.act('ack', command_id=key, status='ok', page=data['page'])
    self.assertFalse(ack['next'])
    self.assertEqual(f.result(1)['status'], 'interrupted')

    self.assertTrue(self.act('capture', **data)['queued'])
    self.assertEqual(self.act('capture', 422, **dict(data, page=dict(data['page'], protected=True)))['error'],
                     'region_unavailable')
    delivery = self.claim(self.author)
    attachment, = delivery['message']['attachments']
    url = f"/api/v1/attachments/{attachment['id']}"
    self.assertEqual(self.author.call('GET', url)[0], 200)
    self.assertTrue(self.status()['session']['must_reobserve'])
    self.assertEqual(self.tool('clear_all')['status'], 'must_reobserve')
    self.assertEqual(self.tool('composer_read')['status'], 'must_reobserve')

    self.load = 'reloaded-document'
    self.epoch = self.status()['session']['grant_epoch']
    self.assertGreater(self.epoch, data['grant_epoch'])
    self.assertEqual(self.act('capture', 409, **data)['error'], 'stale_session')
    self.assertEqual(self.author.call('GET', url)[0], 404)
    self.assertTrue(self.act('capture', **dict(data, grant_epoch=self.epoch))['queued'])
    self.assertEqual(self.tool('composer_read')['status'], 'must_reobserve')
    self.observe(data['page'])
    self.assertFalse(self.status()['session']['must_reobserve'])

  def test_capture_rechecks_locked_calendar_and_ttl(self):
    self.start()
    payload = self.region()
    day = '2029-05-04'
    e = self.api(self.own, 'POST', 'calendar/entries', dict(title='Example', day_date=day, start_minute=600,
                                                              end_minute=625, locked=False), 201)['entry']
    payload.pop('path')
    payload['page'] = dict(at='calendar', entry_id=e['id'], day=day, protected=False,
                           elements=[dict(id=f"e:{e['id']}", box=[.2, .2, .1, .1])])
    self.act('capture', **payload)
    self.clock.advance(301)
    self.assertIsNone(self.claim(self.author)['message'])
    self.act('capture', **payload)
    self.api(self.own, 'PATCH', f"calendar/entries/{e['id']}", dict(action='lock', expected_version=1))
    self.assertIsNone(self.claim(self.author)['message'])
    self.act('capture', 422, **payload)

  def test_hot_bundle_replaced_and_locked_between_steps(self):
    page = self.deck()
    self.start()
    f, key = self.command(action='run', run_id='replace', steps=[
      dict(op='look'), dict(op='widget_nav', widget=dict(conv_id=self.cid, msg_id=page['message_id'],
                                                       verb='go', view_id='S2'))])
    self.act('claim', command_id=key, step_ack=True)
    with self.app.db.tx() as c:
      bundle = c.execute('SELECT * FROM widget_bundles WHERE sha256=?', (page['frame']['bundle_sha256'],)).fetchone()
      c.execute("INSERT OR IGNORE INTO widget_bundles VALUES (?,?,?,?,?,?)", ('a'*64, *tuple(bundle)[1:]))
      c.execute("UPDATE widget_states SET bundle_sha256=? WHERE message_id=?", ('a'*64, page['message_id']))
    self.assertFalse(self.act('ack', command_id=key, n=1, status='ok', page=page)['next'])
    self.assertEqual(f.result(1)['blocked_reason'], 'stale')
    self.clock.advance(1)
    day = '2029-05-04'
    e = self.api(self.own, 'POST', 'calendar/entries', dict(title='Other', day_date=day, start_minute=700,
                                                              end_minute=725, locked=False), 201)['entry']
    f, key = self.command(action='run', run_id='lock', steps=[dict(op='look'),
      dict(op='go', target=dict(kind='calendar', day=day, entry_id=e['id']))])
    self.act('claim', command_id=key, step_ack=True)
    self.api(self.own, 'PATCH', f"calendar/entries/{e['id']}", dict(action='lock', expected_version=1))
    self.assertFalse(self.act('ack', command_id=key, n=1, status='ok', page=dict(at='agents'))['next'])
    self.assertEqual(f.result(1)['blocked_reason'], 'unavailable')

  def test_private_delivery_not_a_legacy_target_when_switch_enabled(self):
    self.tool('ask')
    grant = self.act('allow', request_id=self.status()['ask']['id'])['session']
    self.session = grant['id']
    mid = self.claim(self.author)['message']['id']
    self.assertEqual(self.observe(dict(at='message', message_id=mid)), {'at': 'private'})
    self.assertEqual(self.tool('show', target=dict(kind='message', message_id=mid))['status'], 'unavailable')

  def test_older_page_never_runs_a_partial_sequence(self):
    self.start()
    f, key = self.command(action='discover')
    requested = self.act('claim', command_id=key)['ops']
    ops = {name: 'unsupported' if name in screen.ops.PRESENT else None for name in requested}
    self.act('ack', command_id=key, n=0, ops=ops)
    result = f.result(1)
    self.assertEqual(result['limits']['steps'], 1)
    self.assertEqual(set(result['unsupported_operations']), set(screen.ops.PRESENT))
    self.assertTrue(result['operations']['go']['usable_now'])
    f, key = self.command(action='run', run_id='old', steps=[
      dict(op='go', target=dict(kind='chat', conversation_id=self.cid)), dict(op='clear_all')])
    answer = self.act('claim', command_id=key, conversation_id=self.cid)
    self.assertEqual(answer['steps'], [])
    self.assertFalse(answer['next'])
    self.assertEqual(f.result(1)['blocked_reason'], 'unsupported')
    self.assertNotIn('command_id', self.status())

  def test_inline_crop_checks_widget_identity_on_intake_claim_and_download(self):
    self.start()
    payload = self.region()
    path = payload.pop('path')
    frame = payload['page']['frame']
    mid = frame['msg_id']
    other = self.deck()['frame']
    page = dict(at='chat', conversation_id=self.cid, message_ids=[mid], protected=False)
    for prefix in ('m', 'w'):
      page['elements'] = [dict(id=f'{prefix}:{mid}', box=[.2, .2, .1, .1])]
      for bad in (None, dict(frame, local_files=True), other, dict(frame, bundle_sha256='0'*64),
                  dict(frame, frame_gen=0)):
        with self.subTest(prefix=prefix, invalid=bad):
          self.act('capture', 422, **dict(payload, page=dict(page, frame=bad) if bad else page))
    element = dict(id=f'm:{mid}', box=[.2, .2, .1, .1])
    message = dict(at='message', message_id=mid, protected=False, elements=[element])
    self.act('capture', 422, **dict(payload, page=message))
    self.assertIsNone(self.claim(self.author)['message'])
    valid = dict(payload, page=dict(page, frame=frame), path=path)
    self.act('capture', 422, **dict(valid, path=['S9']))
    self.act('capture', **valid)
    delivery = self.claim(self.author)
    msg = delivery['message']
    ctx = json.loads(msg['body'].splitlines()[-1])
    self.assertEqual(ctx['widget']['msg_id'], mid)
    self.assertEqual(ctx['path'], path)
    url = f"/api/v1/attachments/{msg['attachments'][0]['id']}"
    self.api(self.author, 'POST', f"deliveries/{delivery['lease_id']}/delivered", {})
    self.assertEqual(self.author.call('GET', url)[0], 200)
    self.act('capture', **dict(payload, page=dict(message, frame=frame)))
    self.guest('visitor')
    with self.app.db.tx() as c:
      guest = c.execute('SELECT principal_id FROM users WHERE username=?', (f'visitor{self.seq}',)).fetchone()[0]
      c.execute('UPDATE widget_states SET author_principal_id=? WHERE message_id=?', (guest, mid))
    self.assertIsNone(self.claim(self.author)['message'])
    self.assertEqual(self.author.call('GET', url)[0], 404)
    self.act('capture', 422, **valid)

  def test_interrupt_solo_composer_claim_and_ack(self):
    self.start()
    rev = self.read()['rev']
    for i, step in enumerate((
        dict(op='composer_edit', conversation_id=self.cid, expected_rev=rev, old_text='review', new_text='delivery'),
        dict(op='composer_read'), dict(op='composer_read'), dict(op='composer_read'))):
      self.clock.advance(1)
      seq = dict(action='run', run_id=f'composer_{i}', steps=[step])
      f, key = self.command(**seq)
      if i:
        self.act('claim', command_id=key, **self.guard)
      if i in (0, 1):
        status = self.act('activity', command_id=key, grant_epoch=self.epoch, interrupt=True)
        self.assertTrue(status['session']['must_reobserve'])
      if not i:
        self.act('claim', 409, command_id=key, composer=self.draft, **self.guard)
      else:
        result = dict(status='blocked', reason='interrupted') if i == 3 else dict(status='ok', interrupted=i == 2)
        ack = self.act('ack', command_id=key, composer=self.draft, **self.guard, **result)
        self.assertFalse(ack['next'])
      out = f.result(1)
      self.assertEqual(out['status'], 'interrupted')
      self.assertEqual(len(out['results']), 1)
      self.assertNotIn('text', out)
      self.assertEqual(self.tool(**seq)['results'], out['results'])
      self.assertIsNone(self.screen.active.full.snapshot)
      self.assertEqual(self.tool('composer_read')['status'], 'must_reobserve')
      self.observe(dict(at='chat', conversation_id=self.cid))
      self.assertFalse(self.status()['session']['must_reobserve'])

  def test_interrupt_precedes_stale_widget(self):
    self.start()
    page = self.deck()
    for i, changed in enumerate((dict(frame_gen=3), dict(bundle_sha256='0'*64))):
      self.clock.advance(1)
      f, key = self.command(action='run', run_id=f'hot_{i}', steps=[
        dict(op='draw', mark=dict(kind='circle', anchor='S2T1')), dict(op='look')])
      self.act('claim', command_id=key, page=page)
      ack = self.act('ack', command_id=key, status='ok', interrupted=True,
                     page=dict(page, frame=dict(page['frame'], **changed)))
      self.assertFalse(ack['next'])
      self.assertEqual(f.result(1)['status'], 'interrupted')
      self.assertEqual(self.tool('clear_all')['status'], 'must_reobserve')
      self.observe(page)

  def test_thread_context_bound_across_ack_and_confirm(self):
    self.start()
    def thread():
      mid = self.api(self.author, 'POST', self.chat + '/messages', dict(body='Field notes'))['message']['id']
      tid = self.api(self.own, 'POST', f'messages/{mid}/comments',
                     dict(quote_text='notes', body='Review'))['thread']['id']
      return dict(at='comment_thread', message_id=mid, comment_thread_id=tid)
    other = thread()
    for change in ('conflict', 'switched', 'dismissed', 'closed'):
      self.clock.advance(1)
      page = thread()
      tid = page['comment_thread_id']
      f, key = self.command(action='run', run_id=change, steps=[
        dict(op='go', target=dict(kind='comment_thread', comment_thread_id=tid)),
        dict(op='arrange', panel='comment_panel', state='closed'), dict(op='look')])
      self.act('claim', command_id=key, step_ack=True)
      if change == 'conflict':
        ack = self.act('ack', command_id=key, status='ok', page=page, conversation_id=self.cid,
                       comment_thread_id=other['comment_thread_id'])
        self.assertFalse(ack['next'])
        self.assertEqual(f.result(1)['status'], 'blocked')
        continue
      context = {} if change == 'dismissed' else dict(conversation_id=self.cid, comment_thread_id=tid)
      ack = self.act('ack', command_id=key, status='ok', page=page, **context)
      args = ack['steps'][0]['args']
      self.assertEqual((args.get('conversation_id'), args.get('comment_thread_id')), (self.cid, tid))
      if change == 'dismissed':
        with self.app.db.tx() as c:
          c.execute('UPDATE comment_threads SET dismissed_at=1 WHERE id=?', (tid,))
      chat = dict(at='chat', conversation_id=self.cid)
      context = dict(page=chat)
      if change == 'switched':
        context = dict(page=other, comment_thread_id=other['comment_thread_id'])
      ack = self.act('ack', command_id=key, n=2, status='ok', conversation_id=self.cid, **context)
      self.assertEqual(ack['next'], change == 'closed')
      if ack['next']:
        self.act('ack', command_id=key, n=3, status='ok', page=chat)
      self.assertEqual(f.result(1)['status'], 'ok' if change == 'closed' else 'blocked')

  def test_search_uses_fresh_ack_context_without_echoing_it(self):
    self.start()
    for mismatch in (False, True):
      self.clock.advance(1)
      f, key = self.command(action='run', run_id=f'search_{int(mismatch)}', steps=[
        dict(op='look'), dict(op='find', surface='chat_search', query='notes')])
      self.act('claim', command_id=key, step_ack=True)
      ack = self.act('ack', command_id=key, status='ok', page=dict(at='message', message_id=self.deck()['message_id']),
                     conversation_id=self.cid)
      self.assertEqual(ack['steps'][0]['args']['conversation_id'], self.cid)
      self.act('ack', command_id=key, n=2, status='ok', page=screen.PRIVATE, conversation_id=self.cid + mismatch)
      result = f.result(1)
      if mismatch:
        self.assertEqual(result['status'], 'blocked')
      else:
        self.assertEqual(result['scene'], screen.PRIVATE)

  def test_protected_report_stops_controls_at_claim_and_continuation(self):
    self.start()
    private = dict(at='agents', protected=True)
    self.assertEqual(self.observe(private), screen.PRIVATE)
    for i, step in enumerate((dict(op='go', target=dict(kind='chat', conversation_id=self.cid)),
                              dict(op='clear_all'), dict(op='clear_mark', mark_id='abc'))):
      for phase in ('claim', 'ack'):
        self.clock.advance(1)
        steps = [step] if phase == 'claim' else [dict(op='look'), step]
        f, key = self.command(action='run', run_id=f'protect_{i}_{phase}', steps=steps)
        if phase == 'ack':
          self.act('claim', command_id=key, step_ack=True)
        answer = self.act(phase, command_id=key, page=private, status='ok')
        self.assertFalse(answer['next'])
        self.assertNotIn('steps', answer)
        self.assertEqual(f.result(1)['blocked_reason'], 'protected')
    self.clock.advance(1)
    f, key = self.command(action='go', target=dict(kind='chat', conversation_id=self.cid))
    self.assertFalse(self.act('claim', command_id=key, page=private)['next'])
    self.assertEqual(f.result(1)['blocked_reason'], 'protected')

  def test_standalone_widget_discovery_supplies_all_binding_fields(self):
    self.start()
    page = self.deck()
    example = self.probe('widget_nav')['operations']['widget_nav']['example']
    widget = example['widget']
    self.assertRegex(widget['bundle_sha256'], '^[0-9a-f]{64}$')
    self.assertGreater(widget['frame_gen'], 0)
    widget.update({k: page['frame'][k] for k in screen.scene.FRAME_KEYS})
    f, key = self.command(**example)
    self.assertTrue(self.act('claim', command_id=key, page=page)['next'])
    self.act('ack', command_id=key, status='ok', page=page)
    self.assertEqual(f.result(1)['status'], 'ok')
