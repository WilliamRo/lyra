"""Synthetic Home read-only projections, revalidation and content-free audit (Task #378)."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import mock

import test_human_dm as dm
from test_server import ServerCase

from lyra_server import projects
from lyra_server.events import ApiError


class ReadScopeTests(ServerCase):
  admin_guests = dm.HumanDmAndMentionsTests.admin_guests
  auth_guest = dm.HumanDmAndMentionsTests.auth_guest
  enroll_guest = dm.HumanDmAndMentionsTests.enroll_guest
  upload_bytes = dm.HumanDmAndMentionsTests.upload_bytes

  def setUp(self):
    dm.HumanDmAndMentionsTests.setUp(self)
    self.owner_client = self.owner()
    self.suffix = str(self.app.events.latest_id())
    self.reader = self.agent(self.owner_client, 'reader' + self.suffix)
    self.author = self.agent(self.owner_client, 'author' + self.suffix)
    self.project = self.api(self.owner_client, 'POST', 'projects', {
      'name': 'Example ' + self.suffix, 'member_ids': [self.author.pid]})['project']
    self.guest = self.enroll_guest(self.owner_client, 'visitor' + self.suffix,
                                   project_ids=[self.project['id']])
    self.note = self.api(self.owner_client, 'POST', 'messages', {
      'to': self.guest.pid, 'body': 'SyntheticRain' + self.suffix})['message']
    self.cid = self.note['conversation_id']
    self.path = f'conversations/{self.cid}'
    self.api(self.owner_client, 'POST', 'senate/senators', {'principal_id': self.reader.pid})

  def audit(self, cid=None):
    rows = self.app.db.all('SELECT tool,SUM(reads) AS n FROM mcp_read_all_audit '
                           'WHERE principal_id=? AND conversation_id=? GROUP BY tool',
                           (self.reader.pid, cid or self.cid))
    return {r['tool']: r['n'] for r in rows}

  def test_existing_and_future_dm_discovery_delta_comments_replies_and_no_side_effects(self):
    actor = self.reader
    before = self.app.events.latest_id()
    ag = self.api(self.author, 'POST', 'messages', {
      'to': self.guest.pid, 'body': self.note['body']})['message']
    reply = self.api(self.guest, 'POST', f"messages/{self.note['id']}/reply", {
      'body': self.note['body'] + ' again'})['message']
    thread = self.api(self.owner_client, 'POST', f"messages/{self.note['id']}/comments", {
      'quote_text': self.note['body'], 'body': 'A note'})['thread']['id']

    def snapshot():
      return [[tuple(row) for row in self.app.db.all('SELECT * FROM ' + table)]
              for table in ('conversation_members', 'conversation_reads', 'message_deliveries', 'messages')]

    unchanged = snapshot()
    for query in ('', f'?since_event={before}', '?compact=1&scope=recent'):
      rows = self.api(actor, 'GET', 'conversations' + query)['conversations']
      views = {r['id']: r for r in rows}
      for cid in (self.cid, ag['conversation_id']):
        entry = views[cid]
        self.assertTrue(entry['read_only'])
        self.assertEqual(entry['unread_count'], 0)
        self.assertNotIn('shared', entry)
        self.assertNotIn('peer', entry)
    page = self.api(actor, 'GET', self.path + '/messages')
    self.assertEqual(page['messages'][-1]['reply_to']['id'], self.note['id'])
    self.assertTrue(page['read_only'])
    self.assertFalse(page['can_pin'])
    self.api(actor, 'GET', self.path + '/pins')
    self.assertEqual(self.api(actor, 'GET', f'comments/{thread}')['messages'][0]['body'], 'A note')
    search = 'messages/search?q=' + self.note['body']
    self.assertEqual(len(self.api(actor, 'GET', search)['results']), 3)
    self.assertEqual(len(self.api(actor, 'GET', search + f'&conversation_id={self.cid}')['results']), 2)
    self.assertEqual(self.audit(), {'rest:list_conversations': 3, 'rest:read_conversation': 1,
                                    'rest:list_pins': 1, 'rest:get_comment_thread': 1, 'rest:search_messages': 2})
    self.assertEqual(self.audit(ag['conversation_id']), {'rest:list_conversations': 3, 'rest:search_messages': 1})
    self.api(actor, 'POST', f"messages/{reply['id']}/reply", {'body': 'no'}, 403)
    self.api(actor, 'POST', f'comments/{thread}/messages', {'body': 'no'}, 403)
    self.api(actor, 'POST', self.path + '/read', {'last_read_message_id': reply['id']}, 403)
    self.assertEqual(unchanged, snapshot())
    with self.app.db.tx() as c:
      c.execute('UPDATE messages SET created_at=1 WHERE conversation_id=?', (self.cid,))
    archive = self.api(actor, 'GET', 'conversations?scope=archived&group=dm')['conversations']
    self.assertIn(self.cid, [r['id'] for r in archive])
    self.assertEqual(self.audit()['rest:list_conversations'], 4)
    self.assertEqual(self.audit(ag['conversation_id'])['rest:list_conversations'], 3)

  def test_conditional_read_audit_and_loss_of_standing(self):
    actor = self.reader
    owner = self.owner_client
    self.api(owner, 'POST', 'senate/consul', {'principal_id': actor.pid})
    self.api(actor, 'GET', self.path)
    headers = {'If-None-Match': actor.last_headers['ETag']}
    self.assertEqual(actor.call('GET', '/api/v1/' + self.path, headers=headers)[0], 304)
    self.api(owner, 'DELETE', f'senate/consuls/{actor.pid}')
    self.assertTrue(self.api(actor, 'GET', self.path)['conversation']['read_only'])
    self.assertEqual(self.audit(), {'rest:get_conversation': 3})
    stale = self.app.db.one('SELECT * FROM principals WHERE id=?', (actor.pid,))
    self.api(owner, 'DELETE', f'senate/senators/{actor.pid}')
    self.assertEqual(actor.call('GET', '/api/v1/' + self.path, headers=headers)[0], 403)
    self.assertNotIn(self.cid, [r['id'] for r in self.app.conversations_for(stale, include_all=True)])
    with self.assertRaises(ApiError):
      self.app.conversation_messages(stale, self.cid, include_all=True)
    self.assertFalse(self.app.search_messages(stale, self.note['body'], include_all=True)['results'])
    self.assertEqual(self.audit(), {'rest:get_conversation': 3})

  def test_sent_original_metadata_and_previews_no_store_pending_and_mid_io_revocation(self):
    owner, actor = self.owner_client, self.reader
    st, uploaded = self.upload_bytes(owner, dm.TINY_PNG, filename='fixture.png', content_type='image/png')
    self.assertEqual(st, 200)
    aid = uploaded['attachment']['id']
    path = 'attachments/' + str(aid)
    self.api(actor, 'GET', path, expected=403)
    self.api(actor, 'GET', path + '?metadata=1', expected=403)
    self.assertFalse(self.audit())
    self.api(owner, 'POST', self.path + '/messages', {'body': 'Sent', 'attachment_ids': [aid]})
    self.assertEqual(self.api(owner, 'GET', path), dm.TINY_PNG)
    headers = {'If-None-Match': owner.last_headers['ETag']}
    self.assertEqual(owner.call('GET', '/api/v1/' + path, headers=headers)[0], 304)
    for viewer in (actor, self.guest):
      for variant in ('', '?metadata=1', '?thumb=1', '?view=1'):
        status, raw = viewer.call('GET', '/api/v1/' + path + variant, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(viewer.last_headers['Cache-Control'], 'private, no-store')
        self.assertEqual(viewer.last_headers['Vary'], 'Cookie, Authorization' if viewer is actor else 'Cookie')
        self.assertIsNone(viewer.last_headers.get('ETag'))
        if not variant:
          self.assertEqual(raw, dm.TINY_PNG)
        elif variant == '?metadata=1':
          self.assertTrue(raw['available'])
        else:
          self.assertTrue(raw == dm.TINY_PNG or raw.startswith(b'RIFF'))
    self.api(actor, 'POST', 'messages', {'to': 'owner', 'body': 'no', 'attachment_ids': [aid]}, 403)
    original = self.app.read_attachment

    def revoke(*args, **kwargs):
      result = original(*args, **kwargs)
      self.assertFalse(self.app.db.lock._is_owned())
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=NULL WHERE id=?', (actor.pid,))
      return result

    with mock.patch.object(self.app, 'read_attachment', revoke):
      self.assertEqual(actor.call('GET', '/api/v1/' + path, headers=headers)[0], 403)
    self.api(actor, 'GET', path + '?thumb=1', expected=403)
    self.assertEqual(self.audit(), {'rest:read_attachment': 4})

  def test_widget_public_projection_and_quiet_targets(self):
    actor, author = self.reader, self.author
    cid = self.project['conversation_id']
    path = f'conversations/{cid}'
    widget = self.api(author, 'POST', path + '/widgets', {
      'html': '<p>Public</p>', 'mode': 'live', 'title': 'Fixture', 'summary': 'Live',
      'public': {'count': 1}, 'private_states': {str(author.pid): {'hidden': 2}}, 'quiet_actions': True,
    }, 201)['message']
    mid = widget['id']
    url = f'messages/{mid}/widget'
    action = self.api(self.owner_client, 'POST', url + '/actions', {
      'client_action_id': 'quiet-one', 'action': 'mark', 'expected_rev': 1}, 202)['action']
    quiet_mid = action['action_message_id']
    self.assertIsNotNone(quiet_mid)
    self.api(author, 'POST', f'messages/{quiet_mid}/reply', {'body': 'Public follow-up'})
    self.api(self.owner_client, 'POST', path + '/pins', {'message_id': quiet_mid})
    page = self.api(actor, 'GET', path + '/messages')
    self.assertNotIn(quiet_mid, [m['id'] for m in page['messages']])
    self.assertIsNone(page['messages'][-1]['reply_to'])
    self.assertFalse(page['pins'])
    self.assertFalse(self.api(actor, 'GET', path + '/pins')['pins'])
    self.api(actor, 'GET', f'messages/{quiet_mid}/location', expected=404)
    state = self.api(actor, 'GET', url)
    self.assertEqual(state['public'], {'count': 1})
    self.assertIsNone(state['private'])
    self.assertIsNone(state['my_action'])
    self.assertFalse(state['can_manage_collaborators'] or state['can_edit_state'])
    bundle = url + '/bundle?sha256=' + state['bundle_sha256']
    self.assertEqual(self.api(actor, 'GET', bundle)['html'], '<p>Public</p>')
    self.assertEqual(actor.last_headers['Cache-Control'], 'private, no-store')
    self.assertEqual(actor.last_headers['Vary'], 'Cookie, Authorization')
    self.api(actor, 'GET', url + '/chat')
    self.api(actor, 'GET', url + '/audit')
    self.api(actor, 'PATCH', url, {'expected_rev': 1, 'title': 'no'}, 403)
    self.api(self.owner_client, 'DELETE', f'senate/senators/{actor.pid}')
    self.api(actor, 'GET', bundle, expected=403)
    self.assertEqual(self.audit(cid), {'rest:read_conversation': 1, 'rest:list_pins': 1, 'rest:widget_state': 1,
                                      'rest:widget_bundle': 1, 'rest:widget_chat': 1, 'rest:widget_audit': 1})

  def test_missing_original_returns_410_without_audit(self):
    status, upload = self.upload_bytes(self.owner_client, b'synthetic missing original')
    self.assertEqual(status, 200)
    aid = upload['attachment']['id']
    self.api(self.owner_client, 'POST', self.path + '/messages', {'body': 'Fixture', 'attachment_ids': [aid]})
    row = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (aid,))
    (self.app.settings.attachments_path / row[0]).unlink()
    for suffix in ('', '?metadata=1', '?thumb=1', '?view=1'):
      status, err = self.reader.call('GET', f'/api/v1/attachments/{aid}' + suffix,
                                     headers={'If-None-Match': '*'})
      self.assertEqual((status, err['error']), (410, 'attachment_gone'))
    self.assertFalse(self.audit())

  def test_rest_member_reads_finish_beside_open_writer(self):
    cid = self.project['conversation_id']
    path = f'conversations/{cid}'
    actor = self.author
    task = self.api(self.owner_client, 'POST', f"projects/{self.project['id']}/tasks",
                    {'title': 'WAL', 'assignee_ids': [actor.pid]})['task']
    since = self.app.events.latest_id()
    status, upload = self.upload_bytes(actor, b'Synthetic note')
    self.assertEqual(status, 200)
    aid = upload['attachment']['id']
    msg = self.api(actor, 'POST', path + '/messages', {'body': 'Synthetic note', 'attachment_ids': [aid]})['message']
    mid = msg['id']
    tid = self.api(self.owner_client, 'POST', f'messages/{mid}/comments',
                   {'quote_text': 'Synthetic', 'body': 'Fixture'})['thread']['id']
    wid = self.api(actor, 'POST', path + '/widgets', {
      'html': '<p>Test</p>', 'title': 'Test', 'mode': 'live', 'summary': 'Snapshot'}, 201)['message']['id']
    own = self.api(self.owner_client, 'POST', 'messages', {'to': self.reader.pid, 'body': 'Joined'})['message']
    paths = ('conversations', f'conversations?since_event={since}', path, path + '/messages', path + '/pins',
             'messages/search?q=Synthetic', f'messages/search?q=Synthetic&conversation_id={cid}',
             f'messages/{mid}/location', f'messages/{mid}/lifecycle', f'comments/{tid}', f'attachments/{aid}',
             f'messages/{wid}/widget', f'messages/{wid}/widget/bundle', f'messages/{wid}/widget/chat',
             f'messages/{wid}/widget/audit', 'projects', f"tasks/{task['id']}/timeline", f"tasks/{task['id']}/history")

    def read_all():
      for route in paths:
        response = self.api(actor, 'GET', route)
        if route == path + '/messages':
          self.assertEqual(next(m['body'] for m in response['messages'] if m['id'] == mid), 'Synthetic note')
      # A Senator reading only a joined conversation has no audit write either.
      self.api(self.reader, 'GET', f"conversations/{own['conversation_id']}")

    with ThreadPoolExecutor(max_workers=1) as pool:
      with self.app.db.tx() as c:
        self.assertEqual(c.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        c.execute("UPDATE messages SET body='Uncommitted' WHERE id=?", (mid,))
        pool.submit(read_all).result(timeout=8)
    self.assertFalse(self.audit(own['conversation_id']))

  def _race(self, actor, path, target, method, write, headers=None):
    """Pause inside the HTTP reader until a separate writer has committed."""
    entered, resume = Event(), Event()
    original = getattr(target, method)

    def pause(*args, **kwargs):
      result = original(*args, **kwargs)
      self.assertFalse(self.app.db.lock._is_owned())
      self.assertEqual(self.app.db.conn.execute('PRAGMA query_only').fetchone()[0], 1)
      entered.set()
      self.assertTrue(resume.wait(12), 'reader was not released')
      return result

    def commit():
      with self.app.db.tx() as c:
        write(c)

    with mock.patch.object(target, method, pause), ThreadPoolExecutor(max_workers=2) as pool:
      request = pool.submit(actor.call, 'GET', '/api/v1/' + path, headers=headers)
      try:
        self.assertTrue(entered.wait(5), 'projection did not reach a pooled reader')
        pool.submit(commit).result(timeout=5)
      finally:
        resume.set()
      return request.result(timeout=5)

  def test_writer_commits_during_member_and_spectator_gantt_projection(self):
    pid = self.project['id']
    task = self.api(self.owner_client, 'POST', f'projects/{pid}/tasks',
                    {'title': 'Timeline', 'assignee_ids': [self.author.pid]})['task']
    for actor in (self.author, self.reader):
      old = self.app.db.one('SELECT name FROM projects WHERE id=?', (pid,))[0]
      status, result = self._race(actor, f"tasks/{task['id']}/timeline", projects, 'load_gantt_timeline',
                                  lambda c: c.execute('UPDATE projects SET name=? WHERE id=?', (old + 'x', pid)))
      self.assertEqual(status, 200, result)
      self.assertEqual(result['task']['project_name'], old)
      self.assertEqual(self.app.db.one('SELECT name FROM projects WHERE id=?', (pid,))[0], old + 'x')
    self.assertEqual(self.audit(task['conversation_id']), {'rest:get_task_timeline': 1})

  def test_join_cannot_erase_audit_and_removal_cannot_expose_member_projection(self):
    cid = self.project['conversation_id']
    actor = self.reader
    path = f'conversations/{cid}'
    pair = (cid, actor.pid)
    status, data = self._race(actor, path, self.app, 'conversation_for', lambda c: c.execute(
      'INSERT INTO conversation_members(conversation_id,principal_id) VALUES (?,?)', pair))
    self.assertEqual(status, 200, data)
    self.assertTrue(data['conversation']['read_only'])
    self.assertEqual(self.audit(cid), {'rest:get_conversation': 1})
    self.assertFalse(self.api(actor, 'GET', path)['conversation']['read_only'])
    status, data = self._race(actor, path, self.app, 'conversation_for', lambda c: c.execute(
      'DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', pair))
    self.assertEqual(status, 403, data)
    self.assertNotIn('conversation', data)
    self.assertEqual(self.audit(cid), {'rest:get_conversation': 1})

  def test_revocation_during_projection_never_returns_data_or_304_or_logs(self):
    actor = self.reader
    for change, expected in (('UPDATE principals SET role=NULL WHERE id=?', 403),
                             ("UPDATE principals SET status='revoked' WHERE id=?", 401),
                             ("UPDATE credentials SET status='revoked' WHERE principal_id=?", 401)):
      with self.subTest(change=change):
        with self.app.db.tx() as c:
          c.execute("UPDATE principals SET role='senator',status='admitted' WHERE id=?", (actor.pid,))
        self.api(actor, 'GET', self.path)
        headers = {'If-None-Match': actor.last_headers['ETag']}
        before = self.audit()
        status, data = self._race(actor, self.path, self.app, 'conversation_for',
                                  lambda c: c.execute(change, (actor.pid,)), headers)
        self.assertEqual(status, expected, data)
        self.assertNotIn('conversation', data)
        self.assertIsNone(actor.last_headers.get('ETag'))
        self.assertEqual(self.audit(), before)
    self.assertEqual(actor.call('GET', '/api/v1/conversations')[0], 401)
