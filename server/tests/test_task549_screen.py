"""The screen protocol over real cookies, MCP and SSE."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS)]
from test_task548_drafts import DraftCase, Client, PASSWORD
from lyra_server import screen, guest_mcp


TAB = 'one-tab-with-a-long-id'
OTHER = 'duplicate-tab-another-id'


class ScreenTests(DraftCase):
  def setUp(self):
    super().setUp()
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': self.author.pid})
    self.session = ''
    self.screen = self.app.screen
    self.pool = ThreadPoolExecutor(2)
    self.addCleanup(self.pool.shutdown)
    self.addCleanup(self.app.logout, next(iter(self.own.jar)).value)

  def tool(self, action, who=None, **args):
    status, result = (who or self.author).call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
      'params': {'name': 'screen', 'arguments': dict(args, action=action)}})
    self.assertEqual(status, 200)
    if 'error' in result:
      return result['error']
    return result['result']['structuredContent']

  def status(self, who=None, tab=TAB):
    return self.api(who or self.own, 'GET', 'screen?tab_id=' + tab)

  def act(self, op, expected=200, who=None, **args):
    body = dict({'tab_id': TAB, 'session_id': self.session}, **args)
    if op == 'stop':
      return self.api(who or self.own, 'DELETE', 'screen', body, expected)
    return self.api(who or self.own, 'POST', 'screen/' + op, body, expected)

  def start(self):
    grant = self.act('start', agent_id=self.author.pid)['session']
    self.session = grant['id']
    self.assertEqual(grant['scope'], 'look_and_show')
    self.assertEqual(grant['until'], self.app.now() + 1800)

  def command(self, target=None):
    future = self.pool.submit(self.tool, 'show', target=target) if target else self.pool.submit(self.tool, 'look')
    for _ in range(120):
      key = self.status().get('command_id')
      if key:
        return future, key
      if future.done():
        self.fail(future.result())
      time.sleep(.01)
    self.fail('no command')

  def report(self, page, target=None):
    future, key = self.command(target)
    self.act('claim', command_id=key)
    self.act('ack', command_id=key, status='ok', page=page)
    return future.result(timeout=2)

  def test_auth_and_origin(self):
    plain = self.agent(self.own, f'kit{self.seq}')
    with patch.object(screen, '_target', side_effect=AssertionError):
      self.assertEqual(self.tool('show', plain, target={'url': '/'})['error'], 'forbidden')
    self.act('start', 403, agent_id=plain.pid)
    guest = self.guest('Mira')
    token = Client(self.base, origin=None)
    token.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    self.assertNotIn('screen', {t['name'] for t in guest_mcp.TOOLS})
    self.assertEqual(self.tool('ask', token)['code'], -32602)
    for who in (guest, plain):
      self.assertIn(who.call('GET', '/api/v1/screen?tab_id=' + TAB)[0], (401, 403))
    self.act('start', 422, tab_id='short', agent_id=self.author.pid)
    self.own.origin = 'https://unrelated.invalid'
    self.act('start', 403, agent_id=self.author.pid)
    self.own.origin = self.base
    self.api(self.own, 'POST', 'senate/consuls', {'principal_id': plain.pid})
    self.assertEqual(self.tool('ask', plain)['status'], 'pending')
    self.act('decline', request_id=self.status()['ask']['id'])

  def test_pending_cooldown_and_expiry(self):
    other = self.agent(self.own, f'ash{self.seq}')
    self.api(self.own, 'POST', 'senate/senators', {'principal_id': other.pid})
    self.assertEqual(self.tool('ask'), {'status': 'pending'})
    self.assertEqual(self.tool('ask', other), {'status': 'busy'})
    request = self.status()['ask']
    self.assertEqual(self.status(self.owner())['ask']['id'], request['id'])
    self.act('decline', request_id=request['id'])
    self.clock.advance(3599)
    self.assertEqual(self.tool('ask'), {'status': 'declined'})
    self.clock.advance(1)
    self.assertEqual(self.tool('ask'), {'status': 'pending'})
    self.clock.advance(60)
    self.assertEqual(self.tool('ask'), {'status': 'timed_out'})
    self.clock.advance(599)
    self.assertEqual(self.tool('ask'), {'status': 'timed_out'})
    self.clock.advance(1)
    self.assertEqual(self.tool('ask'), {'status': 'pending'})
    key = self.status()['ask']['id']
    self.act('decline', request_id=key)
    self.start()
    self.assertEqual(self.tool('ask'), {'status': 'allowed'})
    self.act('extend', 409)
    self.clock.advance(1680)
    self.assertEqual(self.act('extend')['session']['until'], self.app.now() + 1800)
    self.clock.advance(1800)
    self.assertNotIn('session', self.status())

  def test_unsequenced_sse_claim_binding_and_logout(self):
    other = self.owner()
    latest = self.app.events.latest_id()
    with self.own.opener.open(self.base + f'/api/v1/events?last={latest}', timeout=4) as stream:
      self.assertTrue(stream.readline().startswith(b'retry:'))
      self.assertEqual(stream.readline(), b'\n')
      self.tool('ask')
      self.assertEqual(stream.readline(), b'event: screen_ask\n')
      self.assertEqual(stream.readline(), b'data: {}\n')
      self.assertEqual(stream.readline(), b'\n')
      key = self.status()['ask']['id']
      self.session = self.act('allow', request_id=key)['session']['id']
      self.act('allow', 409, who=other, request_id=key)
      self.assertNotIn('ask', self.status(other))
      self.assertNotIn('session', self.status(other))
      self.assertNotIn('session', self.status(tab=OTHER))
      self.assertEqual(stream.readline(), b'event: screen_session\n')
      stream.readline()
      stream.readline()
      seq = self.screen.seq
      future, key = self.command()
      self.assertEqual(self.app._mcp_waiters_total, 0)
      self.assertEqual(stream.readline(), b'event: screen_cmd\n')
      self.assertIn(key.encode(), stream.readline())
      self.assertEqual(self.screen.since(seq, 'unrelated')[1], [])
      self.assertEqual(self.screen.since(self.screen.seq, self.screen.active.auth)[1], [])
      self.assertEqual(self.app.events.latest_id(), latest)
      self.act('claim', 409, who=other, command_id=key)
      self.act('claim', 409, tab_id=OTHER, command_id=key)
      self.act('ack', 409, command_id=key, status='ok')
      self.act('claim', command_id=key)
      self.act('claim', 409, command_id=key)
      self.assertNotIn('command_id', self.status())
      self.api(self.own, 'POST', 'auth/logout', {})
      self.assertEqual(future.result(timeout=1), {'status': 'unknown'})
      self.assertIsNone(self.screen.active)

  def test_page_folding_and_typed_acl(self):
    self.start()
    msg = self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Ready'})['message']
    with self.app.db.tx() as c:
      cid = c.execute("INSERT INTO conversations(kind,dm_pair_key,created_at) VALUES('human_dm','private',1)").lastrowid
    agent = self.agent(self.own, f'fern{self.seq}')
    p = self.api(self.own, 'POST', 'projects', {'name': 'Restricted', 'member_ids': [agent.pid]})['project']
    task = self.api(self.own, 'POST', f"projects/{p['id']}/tasks", {'title': 'Restricted', 'assignee_ids': [agent.pid]})['task']
    day = '2026-04-15'
    entry = self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title='Personal', locked=True,
                     start_minute=600, end_minute=660, timezone='UTC'), 201)['entry']
    for target in ({'url': 'https://example.invalid'}, {'kind': 'chat', 'conversation_id': True},
                   {'kind': 'chat', 'conversation_id': cid}, {'kind': 'message', 'message_id': msg['id'], 'css': ''},
                   {'kind': 'widget', 'message_id': msg['id']}, {'kind': 'project', 'project_id': p['id']},
                   {'kind': 'task', 'task_id': task['id']}, {'kind': 'calendar', 'day': '2026-02-31'},
                   {'kind': 'calendar', 'day': day, 'entry_id': entry['id']}):
      self.assertEqual(self.tool('show', target=target), {'status': 'unavailable'}, target)
    for page in ({'at': 'settings'}, {'at': 'chat', 'conversation_id': cid},
                 {'at': 'calendar', 'day': day, 'entry_id': entry['id']}, {'at': 'sign-in'}, {'at': 'invites'}):
      self.assertEqual(self.report(dict(page, text='sensitive', composer='empty')), {'at': 'private'})
    page = {'at': 'chat', 'conversation_id': self.cid, 'composer': 'empty', 'message_ids': [msg['id']]}
    self.assertEqual(self.report(dict(page, text='never', message_ids=[msg['id'], 100000], query='hidden')), page)
    for target in (dict(kind='chat', conversation_id=self.cid), dict(kind='message', message_id=msg['id']),
                   dict(kind='project', project_id=self.project['id']), dict(kind='calendar', day=day)):
      self.assertEqual(self.report(page, target), {'status': 'ok', 'page': page})
      self.clock.advance(1)

  def test_calendar_v76_lock_is_inherited_and_rechecked(self):
    day = '2028-02-29'

    def create(**fields):
      return self.api(self.own, 'POST', 'calendar/entries',
                      dict(title='Reading', day_date=day, **fields), 201)['entry']

    parent = create(start_minute=600, end_minute=720, locked=False)
    part = create(parent_id=parent['id'], start_minute=610, end_minute=625, locked=False)
    private_part = create(parent_id=parent['id'], start_minute=630, end_minute=660, locked=True)
    self.start()
    target = dict(kind='calendar', day=day, entry_id=part['id'])
    page = dict(at='calendar', day=day, entry_id=part['id'])
    self.assertEqual(self.report(page, target), {'status': 'ok', 'page': page})
    self.clock.advance(1)
    future, key = self.command(target)
    self.act('claim', command_id=key)
    self.api(self.own, 'PATCH', f"calendar/entries/{parent['id']}",
             dict(action='lock', expected_version=parent['version']))
    self.act('ack', 409, command_id=key, status='ok', page=page)
    self.assertEqual(future.result(timeout=1), {'status': 'unavailable'})
    self.clock.advance(1)
    for item in (parent, part, private_part, create(kind='birthday'), create(kind='errand')):
      seq = self.screen.seq
      self.assertEqual(self.tool('show', target=dict(target, entry_id=item['id'])), {'status': 'unavailable'})
      self.assertEqual(self.screen.seq, seq)
      self.assertEqual(self.report(dict(page, entry_id=item['id'])), {'at': 'private'})

  def test_calendar_birthdays_only_on_valid_anniversaries(self):
    self.start()
    for kind in ('birthday', 'errand'):
      item = self.api(self.own, 'POST', 'calendar/entries', dict(kind=kind, day_date='2000-02-29',
                      title='Date', locked=False), 201)['entry']
      for day in ('2027-02-28', '2027-02-29', '2028-03-01', '2028-02-29'):
        target = dict(kind='calendar', day=day, entry_id=item['id'])
        page = dict(at='calendar', day=day, entry_id=item['id'])
        if kind == 'birthday' and day == '2028-02-29':
          self.assertEqual(self.report(page, target), {'status': 'ok', 'page': page})
          self.clock.advance(1)
        else:
          self.assertEqual(self.tool('show', target=target), {'status': 'unavailable'})
          self.assertEqual(self.report(page), {'at': 'private'})

  def test_hidden_quiet_actions_never_reach_agent(self):
    ctrl = self.agent(self.own, f'ash{self.seq}')
    project = self.api(self.own, 'POST', 'projects', {
      'name': 'Notes', 'member_ids': [ctrl.pid, self.author.pid]})['project']
    cid = project['conversation_id']
    mid = self.api(ctrl, 'POST', f'conversations/{cid}/widgets', dict(
      html='<b>Notes</b>', mode='live', title='Notes', summary='Ready', quiet_actions=True), 201)['message']['id']
    hidden = self.api(self.own, 'POST', f'messages/{mid}/widget/actions', dict(
      expected_rev=1, action='save', payload={}, client_action_id='save-1'), 202)['action']['action_message_id']
    self.start()
    seq = self.screen.seq
    self.assertEqual(self.tool('show', target=dict(kind='message', message_id=hidden)), {'status': 'unavailable'})
    self.assertEqual(self.screen.seq, seq)
    self.assertEqual(self.report(dict(at='message', message_id=hidden)), screen.PRIVATE)
    page = dict(at='chat', conversation_id=cid, composer='empty')
    self.assertEqual(self.report(dict(page, message_ids=[hidden, mid, mid, [], hidden, True])),
                     dict(page, message_ids=[mid]))

  def test_read_all_once_per_disclosure(self):
    other = self.agent(self.own, f'ivy{self.seq}')
    project = self.api(self.own, 'POST', 'projects', dict(name='Review', member_ids=[other.pid]))['project']
    task = self.api(self.own, 'POST', f"projects/{project['id']}/tasks",
                    dict(title='Review', assignee_ids=[other.pid]))['task']
    pid = self.author.pid
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='mcp' WHERE principal_id=?", (pid,))
      c.execute("UPDATE principals SET mcp_read_all=1 WHERE id=?", (pid,))
    self.start()
    pc, tc = project['conversation_id'], task['conversation_id']
    chat = dict(at='chat', conversation_id=pc, composer='empty', message_ids=[])
    pp = dict(at='project', project_id=project['id'])
    tp = dict(at='task', task_id=task['id'])

    def reads():
      return dict(self.app.db.all("SELECT conversation_id, SUM(reads) FROM mcp_read_all_audit "
                                  "WHERE principal_id=? AND tool='screen' GROUP BY conversation_id", (pid,)))

    with patch.object(self.app, 'note_mcp_read_all', wraps=self.app.note_mcp_read_all) as audit:
      self.assertEqual(self.report(chat, dict(kind='chat', conversation_id=pc))['page'], chat)
      self.assertEqual(reads(), {pc: 1})
      self.assertEqual(self.report(pp), pp)
      self.assertEqual(self.report(tp), tp)
      self.assertEqual(reads(), {pc: 2, tc: 1})
      self.clock.advance(1)
      self.assertEqual(self.report(tp, dict(kind='project', project_id=project['id']))['page'], tp)
      self.assertEqual(reads(), {pc: 3, tc: 2})
      self.assertEqual(audit.call_count, 4)
      self.clock.advance(1)
      future, key = self.command(dict(kind='task', task_id=task['id']))
      self.act('claim', command_id=key)
      self.act('ack', command_id=key, status='busy')
      self.assertEqual(future.result(timeout=1), {'status': 'busy'})
      self.report(dict(at='chat', conversation_id=self.cid))
      self.assertEqual(audit.call_count, 4)

  def assert_invalidated(self, invalidate):
    seq = self.screen.seq
    invalidate()
    # Inspect immediately, without a browser status request to trigger lazy expiry.
    self.assertIsNone(self.screen.active)
    self.assertIsNone(self.screen.pending)
    self.assertEqual(self.screen.since(seq, 'owner')[1], [('screen_session', {})])

  def check_access_loss(self, invalidate):
    self.start()
    future, key = self.command()
    self.act('claim', command_id=key)
    self.assert_invalidated(invalidate)
    self.assertEqual(future.result(timeout=1), {'status': 'unknown'})

  def test_revoke_wakes_waiter(self):
    self.check_access_loss(lambda: self.app.revoke(self.author.pid))

  def test_demotion_clears_ask_and_wakes_waiter(self):
    self.tool('ask')
    self.assert_invalidated(lambda: self.app.set_senator(self.author.pid, False))
    self.app.set_senator(self.author.pid, True)
    self.check_access_loss(lambda: self.app.set_senator(self.author.pid, False))

  def test_revoke_clears_only_matching_ask(self):
    self.tool('ask')
    self.app.revoke(self.agent(self.own, f'pine{self.seq}').pid)
    self.assertIsNotNone(self.screen.pending)
    self.assert_invalidated(lambda: self.app.revoke(self.author.pid))

  def test_owner_password_reset_clears_ask_and_wakes_waiter(self):
    self.tool('ask')
    self.assert_invalidated(lambda: self.app.reset_password('owner', PASSWORD))
    self.own = self.owner()
    self.check_access_loss(lambda: self.app.reset_password('owner', PASSWORD))

  def test_late_ack_stop_and_rate(self):
    self.start()
    target = dict(kind='chat', conversation_id=self.cid)
    future, key = self.command()
    self.assertEqual(self.tool('look')['status'], 'busy')
    self.assertEqual(self.act('claim', command_id=key)['remaining_ms'], 5000)
    self.clock.advance(5)
    self.act('ack', 409, command_id=key, status='ok')
    self.assertEqual(future.result(timeout=1), {'status': 'unknown'})
    for i in range(20):
      future, key = self.command(target)
      self.act('claim', command_id=key)
      self.act('ack', command_id=key, status='busy')
      self.assertEqual(future.result(timeout=1), {'status': 'busy'})
      if i == 0:
        self.assertEqual(self.tool('show', target=target)['error'], 'rate_limited')
      self.clock.advance(1)
    self.assertEqual(self.tool('show', target=target)['error'], 'rate_limited')
    self.clock.advance(40)
    future, key = self.command(target)
    self.act('stop')
    self.assertEqual(future.result(timeout=1), {'status': 'unknown'})

  def test_live_privilege_and_target_recheck(self):
    self.start()
    future, key = self.command(dict(kind='project', project_id=self.project['id']))
    with self.app.db.tx() as c:
      c.execute('DELETE FROM project_members WHERE project_id=? AND principal_id=?',
                (self.project['id'], self.author.pid))
    self.act('claim', 409, command_id=key)
    self.assertEqual(future.result(timeout=1), {'status': 'unavailable'})
    future, key = self.command()
    self.act('claim', command_id=key)
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET role=NULL WHERE id=?', (self.author.pid,))
    self.act('ack', 409, command_id=key, status='ok', page={'at': 'agents'})
    self.assertEqual(future.result(timeout=1), {'status': 'unknown'})
    self.assertNotIn('session', self.status())

  def test_deadline_without_browser(self):
    self.start()
    with patch.object(screen, 'COMMAND_TTL', .1):
      self.assertEqual(self.tool('look'), {'status': 'unknown'})
      self.assertNotIn('command_id', self.status())
      self.assertIsNone(self.screen.active.command)

  def test_proposal_only_signals_authorized_tab(self):
    self.start()
    seq = self.screen.seq
    draft = self.propose()
    hints = self.screen.since(seq, self.screen.active.auth)[1]
    self.assertEqual(hints, [('screen_session', dict(tab_id=TAB, session_id=self.session, conversation_id=self.cid,
                                                   draft_id=draft['id'], version=1))])
    self.assertEqual(self.screen.since(seq, 'other')[1], [])
    self.act('stop')
    seq = self.screen.seq
    self.propose(if_version=1)
    self.assertEqual(self.screen.seq, seq)
