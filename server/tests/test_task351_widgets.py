"""The chat log, claim channel, and authenticated state read have different audiences."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import hashlib
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_guest_federation_b1 import _GuestFederationBase, TRUSTED_HOME
from lyra_server import backup, db
from lyra_server.guest_stream import GuestStream
from test_server import Client
from lyra_server.widgets import bundle_path


class MigrationTests(unittest.TestCase):
  def test_v47_upgrade_parity_and_restart(self):
    self.assertEqual(db.SCHEMA_VERSION, 74)
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'old.sqlite'
      sql = db._schema_sql()
      before, after = sql.split('-- Widgets v48 begin')
      legacy = '\n'.join(s for s in before.splitlines() if not s.startswith(('  message_kind ', '  widget_message_id ')))
      tail = after.split('-- Widget chat v49 end')[1].split('-- Widget bots v52 begin')[0]
      with closing(sqlite3.connect(path)) as c:
        c.executescript(legacy + '\n' + tail)
        c.execute("INSERT OR REPLACE INTO meta VALUES('schema_version','47')")
        c.execute("INSERT OR REPLACE INTO meta VALUES('account_secret',?)", ('0' * 64,))
        c.execute("INSERT INTO messages(conversation_id,sender_id,recipient_id,body,mode,priority,state,created_at) "
                  "VALUES(1,1,1,'history','queue',0,'delivered',0)")
        c.commit()
      with closing(db.Database(Path(tmp) / 'new.sqlite')) as fresh:
        def signature(database):
          return {r[0]: [tuple(x) for x in database.all('PRAGMA table_info(' + r[0] + ')')]
                  for r in database.all("SELECT name FROM sqlite_master WHERE type='table' "
                                        "AND (name LIKE 'widget_%' OR name='messages')")}
        for _ in range(2):
          with closing(db.Database(path)) as old:
            self.assertEqual(signature(old), signature(fresh))
            self.assertEqual(old._version(), 74)
            self.assertEqual(tuple(old.one('SELECT message_kind,widget_message_id,body FROM messages')),
                             ('text', None, 'history'))
            self.assertIsNone(old.one('PRAGMA foreign_key_check'))


class WidgetTests(_GuestFederationBase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.ctrl = self.agent(self.o, f'control{self.clock()}'.split('.')[0])
    self.p = self.api(self.o, 'POST', 'projects', {'name': self._testMethodName, 'member_ids': [self.ctrl.pid]})['project']
    self.cid = self.p['conversation_id']
    self.conv = f'conversations/{self.cid}'
    self.spec = dict(html='<b>Hello</b>', mode='live', title='Example', summary='Ready')

  def send(self, status=201, **fields):
    res = self.api(self.ctrl, 'POST', self.conv + '/widgets', dict(self.spec, **fields), status)
    if status == 201:
      self.mid = res['message']['id']
      self.path = f'messages/{self.mid}/widget'
      return res['message']
    return res

  def action(self, actor, key, status=202, **fields):
    body = dict({'client_action_id': key, 'action': 'mark', 'expected_rev': 1}, **fields)
    res = self.api(actor, 'POST', self.path + '/actions', body, status)
    return res['action'] if status == 202 else res

  def test_bundle_upload_dedup_limits_binding_gc(self):
    raw = b'<p>preview</p>'
    url = self.conv + '/widget-bundles'
    code, upload = self.ctrl.call('POST', '/api/v1/' + url, raw, {'Content-Type': 'text/html'})
    self.assertEqual(code, 201, upload)
    sha = hashlib.sha256(raw).hexdigest()
    self.assertEqual(upload['sha256'], sha)
    path = self.settings.attachments_path / bundle_path(sha)
    self.assertEqual(gzip.decompress(path.read_bytes()), raw)
    uid = upload['upload_id']
    other = self.api(self.o, 'POST', url, {'html': raw.decode()}, 201)
    self.assertNotEqual(uid, other['upload_id'])
    self.assertEqual(self.app.db.one('SELECT count(*) FROM widget_bundles WHERE sha256=?', (sha,))[0], 1)
    self.spec.pop('html')
    self.send(422, upload_id=other['upload_id'])
    self.send(upload_id=uid, client_msg_id='one')
    mid = self.mid
    self.assertEqual(self.send(upload_id=uid, client_msg_id='one')['id'], mid)
    self.send(422, upload_id=uid)
    self.send(409, upload_id=uid, client_msg_id='one', title='Changed')
    self.api(self.ctrl, 'POST', self.conv + '/messages', {'client_msg_id': 'one', 'body': 'Ready'}, 409)
    # Length rejection precedes body reads. Sending an unread 256 KiB body can reset
    # the Windows connection before urllib finishes reading the 413 response.
    status, _, error = self._http_raw('POST', '/api/v1/' + url, {
      'Content-Type': 'text/html', 'Authorization': 'Bearer ' + self.ctrl.token,
      'Content-Length': str(256 * 1024 + 1)})
    self.assertEqual((status, error['error']), (413, 'widget_html_too_large'))
    for data, expected in [(b'', 422), (b'\xff', 422),
                           (b'A' * (256 * 1024), 201),
                           (bytes(random.Random(3).choices(range(32, 127), k=240000)), 413)]:
      self.assertEqual(self.ctrl.call('POST', '/api/v1/' + url, data, {'Content-Type': 'text/html'})[0], expected)
    self.clock.advance(86401)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.clock())
    self.assertTrue(path.is_file())
    self.assertFalse(self.app.db.one('SELECT id FROM widget_uploads WHERE bound_message_id IS NULL'))
    self.assertFalse(self.app.db.one('SELECT sha256 FROM widget_bundles WHERE raw_bytes=262144'))

  def test_state_isolation_guest_replay_and_purge(self):
    a, b, watcher = [self.agent(self.o, name) for name in ('first', 'second', 'observer')]
    self.api(self.o, 'PATCH', f"projects/{self.p['id']}", {'member_ids': [self.ctrl.pid, a.pid, b.pid, watcher.pid]})
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (watcher.pid,))
    guest = self._signup(self.o, 'participant', project_ids=[self.p['id']], can_message_agents=True)
    shell, login = self._shell_login(guest.username)
    self.assertTrue(login['capabilities']['widget_v1'])
    secrets = {str(p.pid): {'note': f'only-viewer-{p.pid}'} for p in (a, b, guest)}
    start = self.app.events.latest_id()
    m = self.send(private_states=secrets, public={'n': 0}, height_hint=300, body='Intro')
    self.assertFalse(m['widget']['has_private'])
    for viewer in (a, b, self.ctrl, self.o, watcher, guest, shell):
      state = self.api(viewer, 'GET', self.path)
      self.assertIn('private, no-store', viewer.last_headers['Cache-Control'])
      own = secrets.get(str(getattr(viewer, 'pid', 0)))
      self.assertEqual(state['private'], own)
      self.assertEqual(state['viewer']['is_controller'], viewer == self.ctrl)
      listed = self.api(viewer, 'GET', self.conv + '/messages')['messages'][-1]
      self.assertEqual(listed['message_kind'], 'widget')
      self.assertEqual(listed['widget']['has_private'], bool(own))
      self.assertNotIn('only-viewer', str(listed))
      self.api(viewer, 'GET', self.path + '?viewer_id=' + str(a.pid), expected=400)
    self.assertEqual(self.api(shell, 'GET', self.path + '/bundle')['html'], self.spec['html'])
    self.assertEqual(shell.last_headers['Access-Control-Allow-Origin'], TRUSTED_HOME)
    self.assertEqual(shell.last_headers['Cache-Control'], 'private, no-store')
    self.assertEqual(shell.last_headers['X-Content-Type-Options'], 'nosniff')
    self.assertEqual(shell.last_headers.get_content_type(), 'application/json')
    self.api(a, 'PATCH', self.path, {'expected_rev': 1}, 403)
    for viewer in (self.o, watcher):
      self.api(viewer, 'PATCH', self.path, {'expected_rev': 1}, 422)
    r = self.action(shell, 'guest-private-key', payload={'value': 'payload-secret'})
    self.api(shell, 'DELETE', self.path + '/actions/' + str(r['id']))
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'summary': 'Updated',
                                             'private_states': {str(b.pid): None}})
    self.assertIsNone(self.api(b, 'GET', self.path)['private'])
    self.assertEqual(self.api(a, 'GET', self.path)['private'], secrets[str(a.pid)])
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (self.mid,))[0], 'Intro\n\nUpdated')
    principal = self.app.guest_shell_bearer(shell.token, TRUSTED_HOME, '127.0.0.1')
    events = self.app.events.since(start)
    stream = GuestStream(self.app, principal, shell.token, True, auth_mode='shell_bearer')
    with self.app.db.read():
      stream.prime(self.app.events.session_seq)
    active, frames = stream.process(events, self.app.events.session_seq)
    self.assertTrue(active)
    replay = [(kind, payload) for _, kind, payload in frames]
    for text in ('only-viewer', 'payload-secret', 'guest-private-key'):
      self.assertNotIn(text, str(events) + str(replay))
    self.assertIn('widget', dict(replay))
    self.assertIn('widget_action', dict(replay))
    self.api(self.o, 'PATCH', f"projects/{self.p['id']}", {'member_ids': [self.ctrl.pid]})
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'project_ids': []})
    self.api(shell, 'GET', self.path, expected=404)
    self.assertFalse(self.app.db.one('SELECT 1 FROM widget_private_states WHERE message_id=?', (self.mid,)))
    self.assertFalse([x for ev in events if ev['type'].startswith('widget')
                      for x in self.app.guest_event_updates(principal, ev)])

  def test_action_claim_dedupe_withdraw_reject_and_rate(self):
    self.send()
    with mock.patch.object(self.app, 'delivery_cv_notify', wraps=self.app.delivery_cv_notify) as wake:
      a = self.action(self.o, 'receipt1', payload={'mark': 'value-private'})
      self.assertEqual(a, self.action(self.o, 'receipt1', payload={'mark': 'value-private'}))
      wake.assert_called_once()
    audit_mid = a['action_message_id']
    self.assertEqual(self.api(self.o, 'POST', f'messages/{audit_mid}/cancel', {}, 409)['error'], 'use_widget_withdraw')
    self.assertEqual(self.action(self.o, 'receipt2', 409)['error'], 'action_busy')
    row = self.app.db.all('SELECT recipient_id FROM message_deliveries WHERE message_id=?', (a['action_message_id'],))
    self.assertEqual([r[0] for r in row], [self.ctrl.pid])
    claim = self.api(self.ctrl, 'POST', 'deliveries/claim?wait=0')
    self.assertIn('value-private', str(claim))
    log = self.api(self.ctrl, 'GET', self.conv + '/messages')['messages']
    self.assertNotIn('value-private', str(log))
    self.assertNotIn('receipt1', str(log))
    self.assertEqual(log[-1]['widget_action']['status'], 'pending')
    self.assertEqual(self.api(self.o, 'GET', self.path)['my_action'], a)
    self.assertIsNone(self.api(self.ctrl, 'GET', self.path)['my_action'])
    url = self.path + '/actions/'
    self.api(self.ctrl, 'DELETE', url + str(a['id']), expected=403)
    self.api(self.ctrl, 'POST', url + str(a['id']) + '/reject', {'reason': 'A'*241}, 422)
    self.api(self.ctrl, 'POST', url + str(a['id']) + '/reject', {'reason': 'Closed'})
    self.assertEqual(self.api(self.o, 'POST', f'admin/messages/{audit_mid}/retry', {}, 409)['error'], 'already_resolved')
    self.api(self.o, 'DELETE', url + str(a['id']), expected=409)
    for i in range(4):
      action = self.action(self.o, str(i))
      self.api(self.o, 'DELETE', url + str(action['id']))
      self.assertEqual(self.app.db.one('SELECT state FROM message_deliveries WHERE message_id=?',
                                       (action['action_message_id'],))[0], 'cancelled')
    self.action(self.o, 'slow', 429)
    self.clock.advance(11)
    again = self.action(self.o, 'new')
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, ack_actions=[again['id']]))
    self.assertEqual(self.action(self.o, 'new')['status'], 'applied')
    self.assertEqual(self.action(self.o, 'late', 409)['current_rev'], 2)

  def test_concurrent_revision_and_transaction_rollback(self):
    self.send(private_states={str(self.ctrl.pid): {'a': 1}})
    a = self.action(self.o, 'pending')
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'ack_actions': [a['id'], a['id']]}, 409)
    self.assertEqual(self.api(self.o, 'GET', self.path)['my_action']['status'], 'pending')
    barrier = threading.Barrier(2)
    def patch(i):
      barrier.wait(5)
      return self.ctrl.call('PATCH', '/api/v1/' + self.path, {'expected_rev': 1, 'public': {'n': i},
                                                             'html': f'<b>concurrent {i}</b>',
                                                             'reject_actions': [{'id': a['id'], 'reason': 'later'}]})
    with ThreadPoolExecutor(max_workers=2) as pool:
      results = sorted(pool.map(patch, range(2)))
    self.assertEqual([s for s, _ in results], [200, 409])
    self.assertEqual(results[1][1]['current_rev'], 2)
    state = self.api(self.o, 'GET', self.path)
    winner = state['public']['n']
    self.assertEqual(self.api(self.ctrl, 'GET', self.path + '/bundle')['html'], f'<b>concurrent {winner}</b>')
    self.assertEqual(state['bundle_sha256'], results[0][1]['bundle_sha256'])
    loser = hashlib.sha256(f'<b>concurrent {1 - winner}</b>'.encode()).hexdigest()
    self.assertFalse((self.settings.attachments_path / bundle_path(loser)).exists())
    self.assertEqual(state['my_action']['status'], 'rejected')
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 2, 'ended': True})
    self.assertTrue(self.api(self.o, 'GET', self.path)['ended'])
    self.assertIsNone(self.api(self.ctrl, 'GET', self.path)['private'])
    self.assertEqual(self.action(self.o, 'next', 409, expected_rev=3)['error'], 'widget_ended')

  def test_invalid_inputs_and_static(self):
    for args in (dict(height_hint=True), dict(height_hint=641), dict(title='a'*101), dict(summary='s'*501),
                 dict(controller_principal_id=999999), dict(private_states={'999999': {}})):
      self.send(422, **args)
    self.send(413, public={'v': '界' * 6000})
    self.send(413, private_states={str(self.ctrl.pid): {'v': 'a'*8192}})
    self.send(mode='static')
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'public': {}}, 400)
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1}, 422)
    self.action(self.o, 'x', 400)
    self.send()
    self.action(self.o, 'x', 422, action='multi word')
    self.action(self.o, 'x', 413, payload={'k': 'a'*2048})

  def test_scope_revocation_and_read_only_credentials(self):
    guest = self._signup(self.o, 'remote', project_ids=[self.p['id']], can_message_agents=True)
    shell, _ = self._shell_login(guest.username)
    rest = Client(self.base, origin=None)
    rest.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    private = {str(guest.pid): {'token_number': 15}}
    self.send(private_states=private)
    admin = f'admin/guests/{guest.pid}'
    for suffix, method in (('', 'GET'), ('/bundle', 'GET'), ('/actions', 'POST'), ('/actions/1', 'DELETE')):
      path = '/api/v1/' + self.path + suffix
      status, headers, _ = self._http_raw('OPTIONS', path, {'Origin': TRUSTED_HOME,
                                                           'Access-Control-Request-Method': method})
      self.assertEqual(status, 204)
      self.assertEqual(dict(headers)['Access-Control-Allow-Origin'], TRUSTED_HOME)
      self.assertEqual(rest.call(method, path)[0], 200 if not suffix else 401)
    self.assertEqual(shell.call('PATCH', '/api/v1/' + self.path, {'expected_rev': 1})[0], 403)
    self.assertEqual(shell.call('POST', '/api/v1/' + self.conv + '/widgets', self.spec)[0], 403)
    self.assertEqual(self.api(shell, 'GET', self.path)['private'], private[str(guest.pid)])
    self.api(self.o, 'POST', admin + '/token/revoke')
    self.assertIsNone(self.api(guest, 'GET', self.path)['private'])
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'private_states': private})
    self.api(self.o, 'POST', admin + '/shell-sessions/revoke')
    self.assertIsNone(self.api(guest, 'GET', self.path)['private'])
    self.api(shell, 'GET', self.path, expected=401)
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 2, 'private_states': private})
    self.api(self.o, 'DELETE', admin)
    self.assertFalse(self.app.db.one('SELECT 1 FROM widget_private_states WHERE message_id=?', (self.mid,)))

  def test_private_ceiling_is_cumulative(self):
    members = [self.agent(self.o, f'entry{i}') for i in range(4)]
    self.api(self.o, 'PATCH', f"projects/{self.p['id']}", {'member_ids': [self.ctrl.pid] + [p.pid for p in members]})
    self.send(private_states={str(p.pid): 'A'*8000 for p in members})
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'private_states': {str(self.ctrl.pid): 'A'*900}}, 413)
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['rev'], 1)
    self.assertIsNone(self.api(self.ctrl, 'GET', self.path)['private'])

  def test_cross_conversation_controller_and_upload_scope(self):
    peer = self.agent(self.o, 'elsewhere')
    other = self.api(self.o, 'POST', 'projects', {'name': 'Second', 'member_ids': [peer.pid, self.ctrl.pid]})['project']
    upload = self.api(self.ctrl, 'POST', self.conv + '/widget-bundles', {'html': '<p>Bound</p>'}, 201)
    bad = dict(self.spec, upload_id=upload['upload_id'])
    del bad['html']
    self.api(self.ctrl, 'POST', f"conversations/{other['conversation_id']}/widgets", bad, 422)
    self.send(422, controller_principal_id=peer.pid)
    self.send(422, private_states={str(peer.pid): {'x': 1}})
    self.send()
    self.api(peer, 'GET', self.path, expected=403)
    self.api(peer, 'GET', self.path + '/bundle', expected=403)
    self.action(peer, 'outside', 403)
    self.api(self.o, 'PATCH', f"projects/{self.p['id']}", {'member_ids': []})
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1}, 403)
    self.assertEqual(self.action(self.o, 'orphan', 409)['error'], 'controller_unavailable')

  def test_backup_restores_compressed_sidecar_without_widget_bytes_in_sqlite(self):
    html = '<article>offline restore fixture</article>'
    sibling = self.send(html=html)['id']
    self.send(html=html)
    sha = hashlib.sha256(html.encode()).hexdigest()
    replacement = '<article>new version</article>'
    patch = self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'html': replacement})
    current = patch['bundle_sha256']
    self.assertEqual(current, hashlib.sha256(replacement.encode()).hexdigest())
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      snap, restored = root / 'snapshot.sqlite', root / 'copy' / 'lyra.sqlite'
      archive = backup.backup(self.settings.db_path, snap)['widget_archive']
      self.assertTrue(Path(archive).is_file())
      for text in (html, replacement):
        self.assertNotIn(text.encode(), snap.read_bytes())
      backup.restore(snap, restored)
      with closing(db.Database(restored)) as copy:
        for mid, digest, text in ((sibling, sha, html), (self.mid, current, replacement)):
          file = restored.parent / 'attachments' / bundle_path(digest)
          self.assertEqual(gzip.decompress(file.read_bytes()), text.encode())
          self.assertEqual(copy.one('SELECT bundle_sha256 FROM widget_states WHERE message_id=?', (mid,))[0], digest)
          self.assertEqual(copy.one('SELECT sha256 FROM widget_uploads WHERE bound_message_id=?', (mid,))[0], digest)

  def test_guest_action_wakes_only_controller_and_does_not_raise_human_unread(self):
    guest = self._signup(self.o, 'requester', project_ids=[self.p['id']])
    shell, _ = self._shell_login(guest.username)
    self.send()
    self.assertEqual(self.action(shell, 'disabled', 403)['error'], 'guest_agent_disabled')
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'can_message_agents': True})
    def unread():
      return self.app.conversation_for(self.app.owner_principal(), self.cid)['unread_count']
    before = unread()
    waiting = threading.Event()
    real_wait = self.app.delivery_cv.wait
    def observe(seconds=None):
      waiting.set()
      return real_wait(seconds)
    with mock.patch.object(self.app.delivery_cv, 'wait', side_effect=observe), ThreadPoolExecutor(1) as pool:
      future = pool.submit(self.api, self.ctrl, 'POST', 'deliveries/claim?wait=6')
      self.assertTrue(waiting.wait(3))
      receipt = self.action(shell, 'wake-controller', payload={'n': 5})
      claim = future.result(timeout=3)['message']
    self.assertEqual(claim['id'], receipt['action_message_id'])
    self.assertEqual(claim['sender']['id'], guest.pid)
    self.assertEqual(claim['sender_badge'], 'Guest')
    self.assertEqual(claim['widget_action']['id'], receipt['id'])
    self.assertEqual(before, unread())
    self.api(shell, 'DELETE', self.path + '/actions/' + str(receipt['id']))
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'ack_actions': [receipt['id']]}, 409)
    self.assertEqual(self.api(shell, 'GET', self.path)['my_action']['status'], 'withdrawn')

  def test_simultaneous_actions_create_one_delivery(self):
    self.send()
    def submit(_):
      return self.action(self.o, 'same', payload={'n': 1})
    with ThreadPoolExecutor(3) as pool:
      receipts = list(pool.map(submit, range(3)))
    self.assertEqual(len({r['action_message_id'] for r in receipts}), 1)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages WHERE widget_message_id=?', (self.mid,))[0], 1)
    self.assertEqual(self.action(self.o, 'same', 409, payload={'n': 2})['error'], 'client_action_id_conflict')
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'ended': True})
    self.assertEqual(self.api(self.o, 'GET', self.path)['my_action']['status'], 'rejected')
    self.assertIsNone(self.api(self.ctrl, 'POST', 'deliveries/claim?wait=0')['message'])

  def test_invalid_inline_private_target_never_leaves_a_file(self):
    html = '<i>no orphan</i>'
    self.send(422, html=html, private_states={'999999': {'n': 4}})
    sha = hashlib.sha256(html.encode()).hexdigest()
    self.assertFalse((self.settings.attachments_path / bundle_path(sha)).exists())
    self.assertFalse(self.app.db.one('SELECT 1 FROM widget_bundles WHERE sha256=?', (sha,)))

  def test_guest_authored_state_never_trusts_enum_keys(self):
    guest = self._signup(self.o, 'redwidget', project_ids=[self.p['id']])
    shell, _ = self._shell_login(guest.username)
    path = '/'.join(('', 'Users', 'alice', 'secret'))  # Synthetic home path for the Guest mask.
    term = 'OwnerFixtureTerm'
    self.api(self.o, 'PUT', 'guest-redaction', {'terms': [term]})
    self.addCleanup(self.api, self.o, 'PUT', 'guest-redaction', {'terms': []})
    keys = (path, '.'.join(map(str, (10, 31, 12, 7))), 'lilacfixture' + '.local', term)
    nested = [{key: {'kind': path}} for key in keys]
    private = {'status': path, 'nested': [{'role': path, 'state': [path]}], 'keys': nested}
    public = {'mode': path, 'type': [{'status': path}], 'keys': nested}
    self.send(public=public, private_states={str(guest.pid): private}, title=path, summary=path)
    for viewer in (guest, shell):
      state = self.api(viewer, 'GET', self.path)
      for key in keys:
        self.assertNotIn(key, str(state))
      for field in ('public', 'private'):
        self.assertEqual(state[field]['keys'], [{'<redacted>': {'kind': '<redacted>'}} for _ in keys])
      for value in (state['title'], state['summary'], state['public']['mode'], state['private']['status'],
                    state['private']['nested'][0]['role'], state['public']['type'][0]['status']):
        self.assertEqual(value, '<redacted>')
      self.assertEqual(state['mode'], 'live')
      self.assertEqual(state['viewer']['kind'], 'guest')
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['public'], public)

  def test_guest_authored_key_collisions_preserve_public_and_private_entries(self):
    guest = self._signup(self.o, 'keycollision', project_ids=[self.p['id']])
    shell, _ = self._shell_login(guest.username)
    first = '/'.join(('', 'Users', 'alice', 'a'))
    second = '/'.join(('', 'home', 'bob', 'b'))
    literals = {'<redacted>': 'literal', '<redacted> (2)': 'numbered'}
    def authored(field):
      entries = {first: field + '-a', second: field + '-b', 'keep': 1}
      return {'plain': entries, 'nested': [{**entries, **literals}]}
    public = authored('public')
    self.send(public=public, private_states={str(guest.pid): authored('private')})
    for viewer in (guest, shell):
      state = self.api(viewer, 'GET', self.path)
      for field in ('public', 'private'):
        data = state[field]
        self.assertNotIn(first, str(data))
        self.assertNotIn(second, str(data))
        self.assertEqual(data['plain'], {'<redacted>': field + '-a', '<redacted> (2)': field + '-b', 'keep': 1})
        self.assertEqual(data['nested'], [{**literals, '<redacted> (3)': field + '-a',
                                          '<redacted> (4)': field + '-b', 'keep': 1}])
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['public'], public)

  def test_read_all_widget_spectators_have_no_write_or_private_access(self):
    peer = self.agent(self.o, 'widgetpeer')
    observers = [self.o]
    for role in ('consul', 'senator'):
      user = self.agent(self.o, 'watch' + role)
      with self.app.db.tx() as c:
        c.execute('UPDATE principals SET role=? WHERE id=?', (role, user.pid))
      observers.append(user)
    dm = self.api(self.ctrl, 'POST', 'messages', {'to': peer.pid, 'body': 'Open'})['message']
    self.conv = "conversations/" + str(dm['conversation_id'])
    self.send(private_states={str(peer.pid): {'card': 1}}, public={'score': 2})
    self.action(peer, 'peer-action')
    self.assertEqual(self.api(peer, 'GET', self.path)['private'], {'card': 1})
    for viewer in observers:
      state = self.api(viewer, 'GET', self.path)
      self.assertEqual(state['public'], {'score': 2})
      self.assertIsNone(state['private'])
      self.assertIsNone(state['my_action'])
      self.assertEqual(self.api(viewer, 'GET', self.path + '/bundle')['html'], self.spec['html'])
      self.action(viewer, 'spectate', 403)
      self.api(viewer, 'PATCH', self.path, {'expected_rev': 1}, 403)
      self.api(viewer, 'POST', self.conv + '/widget-bundles', {'html': 'x'}, 403)
    outsider = self.agent(self.o, 'widgetoutsider')
    self.api(outsider, 'GET', self.path, expected=403)
    guest = self._signup(self.o, 'dmwidget', project_ids=[self.p['id']])
    note = self.api(self.ctrl, 'POST', 'messages', {'to': guest.pid, 'body': 'Note'})['message']
    self.conv = "conversations/" + str(note['conversation_id'])
    self.send(mode='static')
    self.api(self.o, 'GET', self.path)
    for viewer in observers[1:]:
      self.assertIsNone(self.api(viewer, 'GET', self.path)['private'])
      self.assertEqual(self.api(viewer, 'GET', self.path + '/bundle')['html'], self.spec['html'])
    self.api(outsider, 'GET', self.path, expected=403)
    other = self._signup(self.o, 'otherdmwidget', project_ids=[self.p['id']])
    dm = self.api(guest, 'POST', 'messages', {'to': other.pid, 'body': 'Hi'})['message']
    sent = self.api(guest, 'POST', f"conversations/{dm['conversation_id']}/widgets",
                    dict(self.spec, mode='static'), 201)['message']
    for viewer in observers + [outsider]:
      expected = 200 if viewer in observers[1:] else 403
      self.api(viewer, 'GET', f"messages/{sent['id']}/widget", expected=expected)
      self.api(viewer, 'GET', f"messages/{sent['id']}/widget/bundle", expected=expected)

  def test_guest_widget_publish_and_pending_upload_limits(self):
    guest = self._signup(self.o, 'uploadwidget', project_ids=[self.p['id']], can_message_agents=True)
    publish, upload = self.conv + '/widgets', self.conv + '/widget-bundles'
    static = dict(self.spec, mode='static')
    for extra in (dict(mode='live'), dict(mode='live', controller_principal_id=self.ctrl.pid),
                  dict(private_states={}), dict(private_states={str(guest.pid): {}})):
      self.api(guest, 'POST', publish, dict(static, **extra), 403)
    self.api(guest, 'POST', publish, dict(static, controller_principal_id=self.ctrl.pid), 422)
    for batch in range(2):
      for i in range(5):
        item = self.api(guest, 'POST', upload, {'html': f'item {batch}-{i}'}, 201)
      with mock.patch('lyra_server.widgets._write_bundle') as write:
        self.api(guest, 'POST', upload, {'html': 'blocked'}, 429)
        self.api(guest, 'POST', publish, static, 429)
        write.assert_not_called()
      self.clock.advance(61)
    with mock.patch('lyra_server.widgets._write_bundle') as write:
      self.assertEqual(self.api(guest, 'POST', upload, {'html': 'full'}, 429)['error'], 'pending_widget_limit')
      write.assert_not_called()
    static.pop('html')
    self.api(guest, 'POST', publish, dict(static, upload_id=item['upload_id']), 201)
    self.api(guest, 'POST', upload, {'html': 'slot open'}, 201)
    for i in range(5):
      self.api(self.ctrl, 'POST', upload, {'html': str(i)}, 201)
    self.api(self.ctrl, 'POST', upload, {'html': 'over'}, 429)
    # Expire reservations without expiring the cookie used to prove access.
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_uploads SET expires_at=? WHERE uploader_principal_id=?', (self.clock(), guest.pid))
    self.api(guest, 'POST', upload, {'html': 'expiry'}, 201)

  def test_guest_widget_action_and_publish_share_post_budget(self):
    guest = self._signup(self.o, 'meterwidget', project_ids=[self.p['id']], can_message_agents=True)
    shell, _ = self._shell_login(guest.username)
    self.send()
    publish = self.conv + '/widgets'
    static = dict(self.spec, mode='static', client_msg_id='fixed')
    self.api(guest, 'POST', publish, static, 201)
    for i, viewer in enumerate([shell, guest, shell, guest]):
      receipt = self.action(viewer, str(i))
      self.api(viewer, 'DELETE', f"{self.path}/actions/{receipt['id']}")
    self.clock.advance(11)
    self.assertEqual(self.action(shell, '3')['id'], receipt['id'])
    self.api(guest, 'POST', publish, static, 201)
    self.assertEqual(self.action(shell, 'overflow', 429)['error'], 'rate_limited')
    self.api(guest, 'POST', publish, dict(static, client_msg_id='other'), 429)
    self.assertEqual(self.app.db.one("SELECT count(*) FROM messages WHERE sender_id=? AND source='guest_api'",
                                     (guest.pid,))[0], 5)
    self.clock.advance(61)
    other = self.api(self.o, 'POST', 'projects', {'name': 'prior posts'})['project']['conversation_id']
    for count in (10, 50):
      with self.app.db.tx() as c:
        c.executemany("INSERT INTO messages(conversation_id,sender_id,recipient_id,priority,body,source,mode,state,created_at) "
                      "VALUES(?,?,?,0,'post','guest_mcp','queue','waiting',?)",
                      [(other, guest.pid, self.ctrl.pid, self.clock())] * count)
      self.assertEqual(self.action(guest, 'still-full', 429)['error'], 'rate_limited')
      self.clock.advance(61)
    self.assertEqual(self.action(shell, 'hourly', 429)['error'], 'rate_limited')
    self.clock.advance(3601)
    self.action(shell, 'hourly')

  def test_guest_widget_errors_hide_existence(self):
    guest = self._signup(self.o, 'idwidget', project_ids=[self.p['id']])
    stranger = self._signup(self.o, 'noproject')
    self.send()
    aid = self.action(self.o, 'secret-action')['id']
    missing = self.api(guest, 'GET', 'messages/99999999/widget', expected=404)
    self.assertEqual(missing['error'], 'not_found')
    for suffix in ('', '/bundle'):
      self.assertEqual(self.api(stranger, 'GET', self.path + suffix, expected=404), missing)
    for viewer in (guest, stranger):
      for action_id in (aid, 99999999):
        self.assertEqual(self.api(viewer, 'DELETE', f'{self.path}/actions/{action_id}', expected=404), missing)

  def test_private_state_is_part_of_initial_idempotency_only(self):
    key = 'matching-private'
    values = {str(self.ctrl.pid): {'a': 1, 'b': 2}}
    self.send(422, mode='static', private_states=values)
    first = self.send(client_msg_id=key, private_states=values)
    self.assertEqual(self.send(client_msg_id=key, private_states={str(self.ctrl.pid): {'b': 2, 'a': 1}})['id'],
                     first['id'])
    self.send(409, client_msg_id=key)
    self.send(409, client_msg_id=key, private_states={str(self.ctrl.pid): {'a': 2}})
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 1, 'private_states': {str(self.ctrl.pid): None}})
    self.assertEqual(self.send(client_msg_id=key, private_states=values)['id'], first['id'])

  def test_widget_restore_validates_entire_archive_before_install_and_removes_stale_sidecar(self):
    for html in ('first widget', 'second widget'):
      self.send(html=html)
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      snap, live = root / 'copy.sqlite', root / 'live.sqlite'
      archive = Path(backup.backup(self.settings.db_path, snap)['widget_archive'])
      with zipfile.ZipFile(archive) as z:
        entries = [(name, z.read(name)) for name in z.namelist()]
      first = root / 'attachments' / entries[0][0]
      first.parent.mkdir(parents=True)
      first.write_bytes(b'keep original')
      with closing(db.Database(live)):
        pass
      before = live.read_bytes()
      for altered in (entries[:-1] + [(entries[-1][0], b'x' * len(entries[-1][1]))],
                      entries[:-1], entries + [('../extra', b'file')]):
        with zipfile.ZipFile(archive, 'w') as z:
          for name, data in altered:
            z.writestr(name, data)
        with self.assertRaises(ValueError):
          backup.restore(snap, live, force=True)
        self.assertEqual(first.read_bytes(), b'keep original')
        self.assertEqual(live.read_bytes(), before)
      archive.unlink()
      with self.assertRaisesRegex(ValueError, 'widget archive'):
        backup.restore(snap, live, force=True)
      with zipfile.ZipFile(archive, 'w') as z:
        for name, data in entries:
          z.writestr(name, data)
      with mock.patch.object(backup, '_install_restored', side_effect=OSError('database swap failed')):
        with self.assertRaisesRegex(OSError, 'swap failed'):
          backup.restore(snap, live, force=True)
      self.assertEqual(first.read_bytes(), b'keep original')
      self.assertFalse((root / 'attachments' / entries[1][0]).exists())
      self.assertEqual(live.read_bytes(), before)
      self.assertNotIn('widget_archive', backup.backup(live, snap))
      self.assertFalse(archive.exists())

  def test_live_swap_scoped_cache_and_joined_org_replay(self):
    guest = self._signup(self.o, 'swapguest', project_ids=[self.p['id']])
    shell, _ = self._shell_login(guest.username)
    sibling = self.send()['id']
    sibling_path = f'messages/{sibling}/widget'
    private = {str(guest.pid): {'note': 'only-the-viewer'}}
    msg = self.send(client_msg_id='stable-card', private_states=private)
    original = msg['widget']['bundle_sha256']
    old = self.api(self.ctrl, 'GET', sibling_path)
    self.assertEqual(old['bundle_sha256'], original)
    url = self.path + '/bundle'
    self.assertEqual(self.api(shell, 'GET', url + '?sha256=' + original)['html'], self.spec['html'])
    self.assertEqual(shell.last_headers['Cache-Control'], 'private, no-store')
    start = self.app.events.latest_id()
    new_html = '<article>second version</article>'
    digest = hashlib.sha256(new_html.encode()).hexdigest()
    change = self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, html=new_html, public={'new': True}))
    self.assertEqual((change['message_id'], change['rev'], change['bundle_sha256']), (self.mid, 2, digest))
    self.assertNotIn('html', change)
    self.assertEqual(self.api(self.ctrl, 'GET', sibling_path), old)
    self.assertEqual(self.api(self.ctrl, 'GET', sibling_path + '/bundle')['html'], self.spec['html'])
    self.assertEqual(self.send(client_msg_id='stable-card', private_states=private)['id'], msg['id'])
    self.assertEqual(self.api(shell, 'GET', self.path)['private'], private[str(guest.pid)])
    for viewer in (self.ctrl, self.o, guest, shell):
      state = self.api(viewer, 'GET', self.path)
      self.assertEqual((state['bundle_sha256'], state['rev'], state['public']), (digest, 2, {'new': True}))
      self.assertEqual(self.api(viewer, 'GET', url)['html'], new_html)
      self.assertEqual(viewer.last_headers['Cache-Control'], 'private, no-store')
      self.assertEqual(viewer.last_headers['X-Content-Type-Options'], 'nosniff')
      mismatch = self.api(viewer, 'GET', url + '?sha256=' + original, expected=409)
      self.assertEqual((mismatch['error'], mismatch['current_sha256']), ('bundle_changed', digest))
      self.assertNotIn('html', mismatch)
      self.assertIn('no-store', viewer.last_headers['Cache-Control'])
      self.assertEqual(self.api(viewer, 'GET', url + '?sha256=' + digest)['html'], new_html)
      expected = 'private, max-age=3600, immutable' if viewer is self.o else 'private, no-store'
      self.assertEqual(viewer.last_headers['Cache-Control'], expected)
      if viewer in (self.o, guest):
        self.assertEqual(viewer.last_headers['Vary'], 'Cookie')
      else:
        self.assertIn('Cookie', viewer.last_headers['Vary'])
        self.assertIn('Authorization', viewer.last_headers['Vary'])
    for stamp in ('', 'Z' * 64, digest + '&sha256=' + original):
      self.api(self.ctrl, 'GET', url + '?sha256=' + stamp, expected=422)
    meta = self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=2, summary='Update'))
    self.assertEqual(meta['bundle_sha256'], digest)
    events = self.app.events.since(start)
    principal = self.app.guest_shell_bearer(shell.token, TRUSTED_HOME, '127.0.0.1')
    stream = GuestStream(self.app, principal, shell.token, True, auth_mode='shell_bearer')
    with self.app.db.read():
      stream.prime(self.app.events.session_seq)
    active, frames = stream.process(events, self.app.events.session_seq)
    self.assertTrue(active)
    for items in ([e['payload'] for e in events if e['type'] == 'widget'],
                  [p for _, kind, p in frames if kind == 'widget']):
      self.assertEqual([(p['message_id'], p['rev'], p['bundle_sha256']) for p in items],
                       [(self.mid, 2, digest), (self.mid, 3, digest)])
      for item in items:
        self.assertFalse({'public', 'private', 'private_states', 'html'} & item.keys())
        self.assertNotIn('only-the-viewer', str(item))
        self.assertNotIn(new_html, str(item))
    self.clock.advance(86401)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.clock())
    self.assertEqual(self.api(self.ctrl, 'GET', sibling_path + '/bundle')['sha256'], original)

  def test_swap_upload_ownership_expiration_reuse_and_rollback(self):
    other = self.api(self.o, 'POST', 'projects', {'name': 'Other', 'member_ids': [self.ctrl.pid]})['project']
    def upload(client, conv, name):
      return self.api(client, 'POST', conv + '/widget-bundles', {'html': name}, 201)
    def replace(uid, status, rev=1, **fields):
      return self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=rev, upload_id=uid, **fields), status)
    first = self.send()
    old_uid = self.app.db.one('SELECT id FROM widget_uploads WHERE bound_message_id=?', (self.mid,))[0]
    wrong_user = upload(self.o, self.conv, 'wrong user')
    wrong_chat = upload(self.ctrl, "conversations/" + str(other['conversation_id']), 'wrong chat')
    expired = upload(self.ctrl, self.conv, 'too old')
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_uploads SET expires_at=? WHERE id=?', (self.clock(), expired['upload_id']))
    for uid in (wrong_user['upload_id'], wrong_chat['upload_id'], expired['upload_id'], old_uid, 999999):
      self.assertEqual(replace(uid, 422)['error'], 'invalid_widget_upload')
    item = upload(self.ctrl, self.conv, 'uploaded version')
    uid = item['upload_id']
    replace(uid, 422, html='two sources')
    replace(uid, 409, rev=3)
    replace(uid, 404, ack_actions=[999999])
    self.assertIsNone(self.app.db.one('SELECT bound_message_id FROM widget_uploads WHERE id=?', (uid,))[0])
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['bundle_sha256'], first['widget']['bundle_sha256'])
    updated = replace(uid, 200)
    self.assertEqual(updated['bundle_sha256'], item['sha256'])
    self.assertEqual(self.api(self.ctrl, 'GET', self.path + '/bundle')['html'], 'uploaded version')
    self.assertEqual(self.app.db.one('SELECT bound_message_id FROM widget_uploads WHERE id=?', (uid,))[0], self.mid)
    for used in (uid, old_uid):
      replace(used, 422, rev=2)
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=2, html='third version'))
    replace(uid, 422, rev=3)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.clock())
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=3, html='over budget'), 429)
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['rev'], 3)

  def test_swap_requires_current_controller_and_valid_html(self):
    outsider = self.agent(self.o, 'outsider351')
    self.api(self.o, 'PATCH', f"projects/{self.p['id']}", {'member_ids': [self.ctrl.pid, outsider.pid]})
    self.send(mode='static')
    self.api(outsider, 'PATCH', self.path, dict(expected_rev=1, html='changed'), 403)
    static_upd = self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, html='changed'))
    self.assertEqual(static_upd['rev'], 2)
    self.send()
    self.api(outsider, 'PATCH', self.path, dict(expected_rev=1, html='changed'), 403)
    self.assertEqual(self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=2, html='changed'), 409)['current_rev'], 1)
    for data, status in (('', 422), ('\ud800', 422), ('x' * (256 * 1024 + 1), 413),
                         (''.join(random.Random(35).choices('abcdefghijklmnopqrstuvwxyz', k=240000)), 413)):
      self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, html=data), status)
    # An escaped JSON string can exceed the old patch body limit, yet fit the raw UTF-8 cap.
    html = '"' * (256 * 1024)
    result = self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=1, html=html))
    self.assertEqual(result['bundle_sha256'], hashlib.sha256(html.encode()).hexdigest())
    self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=2, ended=True))
    ended = self.api(self.ctrl, 'PATCH', self.path, dict(expected_rev=3, html='changed'), 409)
    self.assertEqual(ended['error'], 'widget_ended')
    self.assertEqual(self.api(self.ctrl, 'GET', self.path)['bundle_sha256'], result['bundle_sha256'])
