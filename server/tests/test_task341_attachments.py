"""Joined chat attachments use the remote Shell credential, never the Home server."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import sys
import threading
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_guest_federation_b1 import _GuestFederationBase, TRUSTED_HOME, TRUSTED_PORT, UNTRUSTED_ORIGIN
from test_mcp_task253 import PNG
from test_server import Client
from lyra_server import web
from lyra_server.db import SCHEMA_VERSION
from lyra_server.events import ApiError


MIB = 1024 * 1024


class GuestShellAttachmentsTests(_GuestFederationBase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.project = self.api(self.o, 'POST', 'projects', {'name': self._testMethodName, 'member_ids': []})['project']
    self.cid = self.project['conversation_id']
    self.g = self._signup(self.o, f'upload{self.cid}', project_ids=[self.project['id']])
    self.sh, self.login = self._shell_login(self.g.username)
    self.admin = f'admin/guests/{self.g.pid}'
    self.upload_path = f'/api/v1/attachments?conversation_id={self.cid}'
    self.send_path = f'conversations/{self.cid}/messages'

  def upload(self, data=b'notes', name='notes.txt', mime='text/plain', *, actor=None, cid=None, expected=200):
    path = self.upload_path if cid is None else f'/api/v1/attachments?conversation_id={cid}'
    status, result = (actor or self.sh).call('POST', path, data, {'X-Filename': quote(name), 'Content-Type': mime})
    self.assertEqual(status, expected, result)
    return result['attachment'] if expected == 200 else result

  def send(self, ids, expected=200, **extra):
    result = self.api(self.sh, 'POST', self.send_path, {'attachment_ids': ids, **extra}, expected)
    return result['message'] if expected == 200 else result

  def headers(self):
    return {'Origin': TRUSTED_HOME, 'Authorization': f'Bearer {self.sh.token}',
            'X-Filename': 'draft.txt', 'Content-Type': 'text/plain'}

  def task_chat(self):
    member = self.agent(self.o, f'member{self.cid}')
    project = f"projects/{self.project['id']}"
    self.api(self.o, 'PATCH', project, {'member_ids': [member.pid]})
    task = self.api(self.o, 'POST', project + '/tasks', {'title': 'Files', 'assignee_ids': [member.pid]})['task']
    return task['conversation_id']

  def test_limits_capability_and_credential_isolation(self):
    self.assertEqual(SCHEMA_VERSION, 62)
    self.assertEqual(self.app.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
    for result in (self.login, self.api(self.sh, 'GET', 'me')):
      self.assertIs(result['capabilities']['attachment_upload_v1'], True)
    limits = self.api(self.sh, 'GET', 'attachments/limits')
    self.assertEqual(limits, {
      'max_attachment_bytes': 10 * MIB, 'max_file_attachment_bytes': 2 * MIB, 'max_attachments_per_message': 8,
      'max_attachments_per_widget': 16, 'max_widget_media_bytes': 64 * MIB,
      'max_pending_attachments': 16, 'max_pending_attachment_bytes': 80 * MIB,
    })
    with mock.patch.object(self.settings, 'max_attachment_bytes', 12 * MIB), \
         mock.patch.object(self.settings, 'max_file_attachment_bytes', 4):
      smaller = self.api(self.sh, 'GET', 'attachments/limits')
      self.assertEqual(smaller, dict(limits, max_file_attachment_bytes=4))
      self.upload(expected=413)

    self.api(self.o, 'PATCH', self.admin, {'api_ceiling': 'read_post'})
    rest = Client(self.base, origin=TRUSTED_HOME)
    rest.token = self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    self.assertNotIn('attachment_upload_v1', self.api(rest, 'GET', 'me')['capabilities'])
    self.assertNotIn('max_pending_attachments', self.api(rest, 'GET', 'attachments/limits'))
    self.upload(actor=rest, expected=401)
    self.assertNotIn('Access-Control-Allow-Origin', rest.last_headers)
    with self.assertRaises(ApiError) as denied:
      self.app.upload_attachment(self.app.guest_bearer(rest.token, '127.0.0.1'), PNG, 'a.png', self.cid, 'image/png')
    self.assertEqual(denied.exception.status, 401)
    aid = self.upload()['id']
    payload = {'body': 'no', 'attachment_ids': [aid]}
    self.api(rest, 'POST', self.send_path, payload, 422)
    self.api(rest, 'POST', self.send_path, {'body': 'text is still allowed'})
    self.assertEqual(rest.call('POST', '/mcp', {})[0], 403)
    rest.origin = None
    for name, args in (('upload_attachment', {}), ('send_message', dict(payload, conversation_id=self.cid))):
      status, result = rest.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                                  'params': {'name': name, 'arguments': args}})
      self.assertEqual((status, result['error']['code']), (200, -32602))
    self.assertEqual(self.sh.call('POST', '/mcp', {})[0], 401)
    self.assertNotIn('Access-Control-Allow-Origin', self.sh.last_headers)
    self.send([aid])

  def test_cors_is_scoped_to_upload_and_trusted_shell_only(self):
    def options(path, origin=TRUSTED_HOME, method='POST', expected=204):
      status, pairs, _ = self._http_raw('OPTIONS', path, headers={
        'Origin': origin, 'Access-Control-Request-Method': method,
        'Access-Control-Request-Headers': 'authorization, content-type, x-filename',
      })
      self.assertEqual(status, expected)
      headers = {k.lower(): v for k, v in pairs}
      if expected != 204:
        self.assertFalse(any(k.startswith('access-control-') for k in headers))
      else:
        self.assertEqual(headers['access-control-allow-origin'], TRUSTED_HOME)
        self.assertNotIn('access-control-allow-credentials', headers)
        self.assertIn('Origin', headers['vary'])
        return headers['access-control-allow-headers'].lower()

    self.assertIn('x-filename', options(self.upload_path))
    self.assertNotIn('x-filename', options('/api/v1/' + self.send_path))
    self.assertNotIn('x-filename', options('/api/v1/attachments/limits', method='GET'))
    options(self.upload_path, origin=UNTRUSTED_ORIGIN, expected=403)
    options(self.upload_path, method='PUT', expected=405)
    headers = [*self.headers().items(), ('Origin', TRUSTED_HOME)]
    self.assertEqual(self._http_raw('POST', self.upload_path, headers, b'private')[0], 403)
    for origin in ('null', UNTRUSTED_ORIGIN, None):
      headers = self.headers()
      if origin:
        headers['Origin'] = origin
      else:
        del headers['Origin']
      st, pairs, _ = self._http_raw('POST', self.upload_path, headers, b'private')
      self.assertEqual(st, 403)
      self.assertFalse(any(k.lower().startswith('access-control-') for k, _ in pairs))
    # A different, globally trusted origin is not the origin of this session.
    st, _, _ = self._http_raw('POST', self.upload_path, dict(self.headers(), Origin='https://env.example'), b'no')
    self.assertEqual(st, 401)
    self.upload(actor=self.g)
    self.assertNotIn('Access-Control-Allow-Origin', self.g.last_headers)
    att = self.upload('測試'.encode(), '遠端 100%.txt')
    self.assertEqual(att['filename'], '遠端 100_.txt')
    hdr = self.sh.last_headers
    self.assertEqual(hdr['Access-Control-Allow-Origin'], TRUSTED_HOME)
    self.assertIn('no-store', hdr['Cache-Control'])
    for key in ('Access-Control-Allow-Credentials', 'Set-Cookie', 'Location'):
      self.assertNotIn(key, hdr)
    self.assertEqual(self.app.db.one('SELECT conversation_id FROM guest_upload_chats WHERE attachment_id=?',
                                     (att['id'],))[0], self.cid)
    self.api(self.sh, 'GET', f"attachments/{att['id']}", expected=404)

  def test_explicit_headers_content_and_size_bounds(self):
    for key, value, expected in (
        ('X-Filename', None, 422), ('X-Filename', '%ff.txt', 422), ('X-Filename', 'draft%zz.txt', 422),
        ('X-Filename', '%0A.txt', 422), ('Content-Type', None, 415), ('Content-Type', 'bad', 415)):
      headers = self.headers()
      if value is None:
        del headers[key]
      else:
        headers[key] = value
      self.assertEqual(self._http_raw('POST', self.upload_path, headers, b'bad')[0], expected)
    for key, expected in (('X-Filename', 422), ('Content-Type', 415)):
      headers = [*self.headers().items(), (key, self.headers()[key])]
      self.assertEqual(self._http_raw('POST', self.upload_path, headers, b'bad')[0], expected)
    for data, name, mime in (
        (PNG, 'x.png', 'image/jpeg'), (PNG, 'x.png', 'application/octet-stream'), (PNG, 'x.bundle', 'image/png'),
        (b'# v2 git bundle\n', 'x.bundle', 'application/x-git-bundle'), (b'abc', 'x.patch', 'text/plain'),
        (b'\xff', 'x.txt', 'text/plain'), (b'\xff', 'x.patch', 'text/x-patch'), (b'<svg/>', 'x.png', 'image/png')):
      self.assertNotIn('.bundle', self.upload(data, name, mime, expected=415)['message'])
    for name, mime, limit in (('n.txt', 'text/plain', 2 * MIB), ('n.png', 'image/png', 10 * MIB)):
      # No request body follows. Oversized lengths must be rejected before reading.
      hdrs = {**self.headers(), 'Content-Length': str(limit + 1), 'Content-Type': mime, 'X-Filename': name}
      st, _, result = self._http_raw('POST', self.upload_path, hdrs, timeout=3)
      self.assertEqual((st, result['error']), (413, 'attachment_too_large'))
    self.assertFalse(self.app.db.one('SELECT 1 FROM attachments WHERE uploader_id=?', (self.g.pid,)))

  def test_ordered_attachment_only_reply_and_message_limits(self):
    parent = self.api(self.o, 'POST', self.send_path, {'body': 'Parent'})['message']
    files = [
      (PNG, 'a.png', 'image/png'), (b'\xff\xd8\xffjpeg', 'b.jpg', 'image/jpeg'),
      (b'GIF89a...', 'c.gif', 'image/gif'), (b'RIFF1234WEBP', 'd.webp', 'image/webp'),
      (b'diff', 'change.patch', 'text/x-patch'), (b'x' * (2 * MIB), 'size.txt', 'text/plain'),
      (b'hello', 'first.txt', 'text/plain'), (b'world', 'second.txt', 'text/plain'),
    ]
    ids = [self.upload(*file)['id'] for file in files][::-1]
    self.send(ids, 422, body='@everyone')
    self.send(ids, 404, reply_to=99999999)
    self.assertEqual(self.send(ids, 422, body='x' * 2100)['error'], 'dump_in_group_chat')
    self.send(ids, 413, body='a' * (self.settings.max_message_chars + 1))
    msg = self.send(ids, reply_to=parent['id'], body='')
    self.assertEqual((msg['body'], msg['reply_to']['id']), ('', parent['id']))
    self.assertEqual([a['id'] for a in msg['attachments']], ids)
    self.assertEqual(self.api(self.sh, 'GET', f'attachments/{ids[0]}'), b'world')
    self.assertEqual(tuple(self.app.db.one('SELECT source,mode FROM messages WHERE id=?', (msg['id'],))),
                     ('guest_api', 'queue'))
    self.send(ids, 409)
    for _ in range(4):
      self.api(self.sh, 'POST', self.send_path, {'body': 'next'})
    extra = self.upload()['id']
    self.send([extra], 429)
    self.assertGreater(int(self.sh.last_headers['Retry-After']), 0)
    self.clock.advance(61)
    self.assertEqual(self.send([extra])['body'], '')

  def test_missing_wrong_or_unavailable_staging_rolls_back_the_whole_send(self):
    peer = self._signup(self.o, 'peerfiles', project_ids=[self.project['id']])
    other, _ = self._shell_login(peer.username)
    other_aid = self.upload(actor=other)['id']
    tid = self.task_chat()
    task_aid = self.upload(cid=tid)['id']
    aid, lost, missing = [self.upload()['id'] for _ in range(3)]
    with self.app.db.tx() as c:
      c.execute('DELETE FROM guest_upload_chats WHERE attachment_id=?', (missing,))
    for wrong in (other_aid, task_aid, missing, 99999999):
      self.assertEqual(self.send([aid, wrong], 404)['error'], 'not_found')
    # The same user can stage bundles locally, but cannot bind one remotely.
    bundle = self.upload(b'# v2 git bundle\n', 'local.bundle', 'application/x-git-bundle', actor=self.g)
    self.send([aid, bundle['id']], 415)
    file = self.settings.attachments_path / self.app.db.one(
      'SELECT storage_relpath FROM attachments WHERE id=?', (lost,))[0]
    file.write_bytes(b'')
    self.send([aid, lost], 410)
    file.unlink()
    self.send([aid, lost], 410)
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE sender_id=?', (self.g.pid,)))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM message_attachments WHERE attachment_id=?', (aid,)))
    self.send([aid])
    self.api(self.sh, 'POST', f'conversations/{tid}/messages', {'attachment_ids': [task_aid]})

  def test_invalid_ids_and_body_do_not_downgrade_to_text(self):
    aid = self.upload()['id']
    for ids in (None, str(aid), {}, [True], [0], [-1], [2**63], [1.0], [[1]], [aid, aid], list(range(1, 10))):
      self.assertEqual(self.send(ids, 422, body='keep me')['error'], 'bad_attachment_ids')
    self.send([], 422, body=' ')
    self.send([aid], 422, body=None)
    self.send([aid], 422, body='abc', mode='jump')
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE sender_id=?', (self.g.pid,)))
    self.assertEqual(self.send([aid], body='with caption')['body'], 'with caption')

  def test_grants_before_body_and_write_rate(self):
    agent = self.agent(self.o, 'filesagent')
    grant = self.api(self.o, 'POST', 'projects', {'name': 'Also granted', 'member_ids': [agent.pid]})['project']
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [grant['id']], 'can_message_agents': True})
    dm = self.api(agent, 'POST', 'messages', {'to': self.g.pid, 'body': 'notice'})['message']
    self.assertEqual(dm['conversation_kind'], 'agent_guest')
    headers = {**self.headers(), 'Content-Length': '100'}
    self.assertEqual(self._http_raw('POST', '/api/v1/attachments', headers, timeout=3)[0], 422)
    for raw in ('', '0', '-1', 'x', str(2**63), f"1&conversation_id={grant['conversation_id']}"):
      st, _, _ = self._http_raw('POST', '/api/v1/attachments?conversation_id=' + raw, headers, timeout=3)
      self.assertEqual(st, 422)
    for cid, expected in ((self.cid, 404), (dm['conversation_id'], 403)):
      for path in (f'/api/v1/attachments?conversation_id={cid}', f'/api/v1/conversations/{cid}/messages'):
        # Deliberately withhold the promised body until the server rejects the headers.
        status, pairs, _ = self._http_raw('POST', path, headers, timeout=3)
        self.assertEqual(status, expected)
        self.assertEqual(dict(pairs)['Connection'], 'close')
    self.clock.advance(61)
    for _ in range(20):
      self.upload(expected=404)
    self.assertEqual(self.upload(cid=grant['conversation_id'], expected=429)['error'], 'rate_limited')
    self.assertGreater(int(self.sh.last_headers['Retry-After']), 0)

  def delayed_post(self, path, data, revoke):
    """Pause the client between headers and bytes while a second request commits a revocation."""
    ready = threading.Event()
    original = web.Ctx.read_bytes

    def observe(ctx, *args):
      if ctx.guest_shell and ctx.h.path == path:
        ready.set()
      return original(ctx, *args)

    u = urlsplit(self.base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    headers = self.headers()
    headers['Content-Length'] = str(len(data))
    if path.endswith('/messages'):
      headers['Content-Type'] = 'application/json'
      del headers['X-Filename']
    try:
      with mock.patch.object(web.Ctx, 'read_bytes', observe):
        conn.request('POST', path, headers=headers)
        self.assertTrue(ready.wait(3), 'never reached body read')
        revoke()
        conn.send(data)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())['error']
    finally:
      conn.close()

  def test_revocation_during_upload_leaves_no_db_row_or_bytes(self):
    root = self.settings.attachments_path
    before = {p for p in root.rglob('*') if p.is_file()}
    revoke = lambda: self.api(self.o, 'PATCH', self.admin, {'project_ids': []})
    self.assertEqual(self.delayed_post(self.upload_path, b'draft', revoke), (404, 'not_found'))
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.project['id']]})
    change_origin = lambda: self._trust(self.o, self.g, TRUSTED_PORT)
    self.assertEqual(self.delayed_post(self.upload_path, b'draft', change_origin), (401, 'guest_token_invalid'))
    self.assertEqual(before, {p for p in root.rglob('*') if p.is_file()})
    self.assertIsNone(self.app.db.one('SELECT 1 FROM attachments WHERE uploader_id=?', (self.g.pid,)))

  def test_revocation_during_send_keeps_draft_unbound(self):
    aid = self.upload()['id']
    path = '/api/v1/' + self.send_path
    data = json.dumps({'attachment_ids': [aid]}).encode()
    revoke = lambda: self.api(self.o, 'PATCH', self.admin, {'project_ids': []})
    self.assertEqual(self.delayed_post(path, data, revoke), (404, 'not_found'))
    self.api(self.o, 'PATCH', self.admin, {'project_ids': [self.project['id']]})
    logout = lambda: self.api(self.sh, 'POST', 'auth/guest/shell-logout', {})
    self.assertEqual(self.delayed_post(path, data, logout), (401, 'guest_token_invalid'))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM message_attachments WHERE attachment_id=?', (aid,)))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM messages WHERE sender_id=?', (self.g.pid,)))
    self.upload(expected=401)

  def race(self, path, body, headers=None):
    other, _ = self._shell_login(self.g.username)
    start = threading.Barrier(2, timeout=5)

    def post(client):
      start.wait()
      return client.call('POST', path, body, headers)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
      self.assertEqual(sorted(pool.map(post, [self.sh, other], timeout=35)), [200, 409])

  def test_pending_count_and_bind_races_across_sessions(self):
    ids = [self.upload()['id'] for _ in range(14)]
    self.upload(actor=self.g)  # Locally staged files also count toward the shell's per-guest ceiling.
    self.race(self.upload_path, b'last slot', {'X-Filename': 'last.txt', 'Content-Type': 'text/plain'})
    self.assertEqual(self.app.db.one('SELECT count(*) FROM attachments WHERE uploader_id=?', (self.g.pid,))[0], 16)
    self.clock.advance(61)
    self.assertEqual(self.upload(expected=409)['error'], 'pending_attachment_limit')
    self.race('/api/v1/' + self.send_path, {'attachment_ids': [ids[0]]})
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages WHERE sender_id=?', (self.g.pid,))[0], 1)
    self.upload()
    self.assertEqual(self.upload(expected=409)['error'], 'pending_attachment_limit')
    self.clock.advance(86401)
    self.send([ids[1]], 410)
    with self.app.db.tx() as c:
      self.app.sweep_orphan_attachments(c, self.clock())
    rows = self.app.db.all('SELECT id FROM attachments WHERE uploader_id=?', (self.g.pid,))
    self.assertEqual([r['id'] for r in rows], [ids[0]])
    self.assertIsNone(self.app.db.one('SELECT 1 FROM guest_upload_chats WHERE attachment_id=?', (ids[1],)))
    self.upload()

  def test_pending_bytes_ceiling_across_chats(self):
    image = PNG.ljust(10 * MIB, b'\0')
    ids = [self.upload(image, 'max.png', 'image/png')['id'] for _ in range(8)]
    chat = self.task_chat()
    self.assertEqual(self.upload(b'x', cid=chat, expected=409)['error'], 'pending_attachment_limit')
    self.send(ids)
    self.upload(cid=chat)
