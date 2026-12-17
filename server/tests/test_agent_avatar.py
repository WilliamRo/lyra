"""Task #280: avatar-only writes from ordinary, Consul and OAuth-only seats."""
import base64
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from test_server import Client, PASSWORD, ServerCase, backup
from test_mcp_task253 import PNG, PUBLIC_URL, Task253Base
from lyra_server.events import ApiError


ROUTE = 'agent/avatar'
IMAGES = {'image/png': PNG, 'image/jpeg': b'\xff\xd8\xffjpeg', 'image/webp': b'RIFF1234WEBPwebp'}


class AgentAvatarTests(ServerCase):
  overrides = {'LYRA_MAX_AVATAR_BYTES': '1024'}

  def stored(self):
    return set(self.settings.avatars_path.glob('*'))

  def test_presets_replace_uploads_and_reset_to_initials(self):
    owner = self.owner()
    agent = self.agent(owner, 'artist', checkin=False)
    self.assertEqual(self.api(agent, 'GET', 'attachments/limits')['max_avatar_bytes'], 1024)
    self.api(agent, 'PATCH', ROUTE, {'icon': 'star', 'color': 'teal'})
    for raw in IMAGES.values():
      url = self.api(agent, 'POST', ROUTE, raw)['url']
      self.assertEqual(agent.call('GET', url), (200, raw))
      self.assertEqual(self.board_agent(owner, agent.pid)['avatar'], {'icon': 'star', 'color': 'teal', 'image': url})
    self.assertEqual(self.api(agent, 'PATCH', ROUTE, {'color': '#fed'})['avatar'], {'icon': 'star', 'color': '#fed'})
    self.assertIsNone(self.api(agent, 'DELETE', ROUTE)['avatar'])
    self.assertIsNone(self.board_agent(owner, agent.pid)['avatar'])
    self.api(agent, 'POST', ROUTE, PNG)
    self.assertIsNone(self.api(agent, 'PATCH', ROUTE, {'image': None})['avatar'])

  def test_live_authority_and_guest_safe_audit(self):
    owner, guest = self.owner(), Client(self.base)
    consul = self.agent(owner, 'painter')
    peer = self.agent(owner, 'sitter')
    project = self.api(owner, 'POST', 'projects', {'name': 'Portraits', 'member_ids': [peer.pid]})['project']
    code = self.api(owner, 'POST', 'admin/guests/invites', {'label': 'Reader', 'project_ids': [project['id']]})['code']
    guest_id = self.api(guest, 'POST', 'auth/guest/signup',
                        {'code': code, 'username': 'viewer', 'password': PASSWORD})['user']['principal_id']
    self.api(guest, 'DELETE', ROUTE, expected=403)
    self.api(owner, 'DELETE', ROUTE, expected=401)
    other = ROUTE + '?target_handle=sitter'
    for method, data in [('POST', PNG), ('DELETE', None), ('PATCH', {'icon': 'star'})]:
      self.api(consul, method, other, data, 403)
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    self.api(consul, 'PATCH', ROUTE, {'icon': 'gem'})
    self.api(consul, 'PATCH', ROUTE, {'target_handle': '@Sitter', 'icon': 'sun'})
    self.assertEqual(self.board_agent(owner, peer.pid)['avatar'], {'icon': 'sun'})
    image = self.api(consul, 'POST', other, PNG)['url']
    self.assertEqual(guest.call('GET', image), (200, PNG))
    self.api(consul, 'DELETE', other)
    events = self.app.db.all("SELECT ts,payload FROM events WHERE type='principal' ORDER BY id DESC LIMIT 3")
    for event, operation in zip(events, ('reset', 'upload', 'preset')):
      self.assertEqual(event['ts'], self.clock())
      payload = json.loads(event['payload'])
      self.assertEqual(payload, {'id': peer.pid, 'action': 'updated', 'by': consul.pid, 'operation': operation})
      updates = self.app.guest_event_updates({'id': guest_id}, {'type': 'principal', 'payload': payload})
      self.assertEqual(updates, [('principal', {'id': peer.pid})])
    before = self.stored()
    for handle in ('owner', 'viewer', 'unknown'):
      self.api(consul, 'POST', ROUTE + '?target_handle=' + handle, PNG + b'blocked', 404)
    revoked = self.agent(owner, 'former')
    self.api(owner, 'POST', f'admin/principals/{revoked.pid}/revoke')
    self.api(consul, 'POST', ROUTE + '?target_handle=former', PNG + b'blocked', 403)
    self.api(revoked, 'DELETE', ROUTE, expected=401)
    stale = self.app.principal_for_token(consul.token)
    self.api(owner, 'DELETE', f'senate/consuls/{consul.pid}')
    self.api(consul, 'POST', other, PNG + b'blocked', 403)
    with self.assertRaises(ApiError):
      self.app.update_agent_avatar(stale, 'sitter', 'upload', PNG + b'blocked')
    self.api(owner, 'POST', f'admin/principals/{consul.pid}/revoke')
    with self.assertRaises(ApiError):
      self.app.update_agent_avatar(stale, None, 'reset')
    self.assertEqual(before, self.stored())

  def test_bad_inputs_leave_no_files_or_events(self):
    owner = self.owner()
    a = self.agent(owner, 'badinputs')
    before = self.stored()
    last = self.app.events.latest_id()
    for field in ('id', 'role', 'principal_id', 'display_name', 'pool_id', 'hold', 'image'):
      err = self.api(a, 'PATCH', ROUTE, {'icon': 'sun', field: 'other'}, 422)
      self.assertEqual(err['error'], 'avatar_fields_only')
    for bad in ({}, {'icon': ''}, {'color': 'url(bad)'}, {'target_handle': None, 'icon': 'gem'}):
      self.api(a, 'PATCH', ROUTE, bad, 422)
    self.api(a, 'DELETE', ROUTE, {'role': 'consul'}, 422)
    self.api(a, 'DELETE', ROUTE + '?target_handle=', expected=422)
    self.api(a, 'PATCH', ROUTE + '?target_handle=peer', {'target_handle': 'badinputs', 'color': 'red'}, 422)
    for raw in (b'GIF89a', b'<svg/>', b'plain'):
      self.api(a, 'POST', ROUTE, raw, 415)
    self.api(a, 'POST', ROUTE, PNG + bytes(1024), 413)
    self.assertEqual(before, self.stored())
    self.assertFalse(self.app.db.one("SELECT 1 FROM events WHERE type='principal' AND id>?", (last,)))

  def test_quota_shared_between_rest_and_mcp_by_actor(self):
    o = self.owner()
    actor, peer = self.agent(o, 'quota'), self.agent(o, 'spare')
    self.api(o, 'POST', 'senate/consuls', {'principal_id': actor.pid})
    self.addCleanup(o.call, 'DELETE', f'/api/v1/senate/consuls/{actor.pid}')
    args = {'mime': 'image/png', 'data_base64': base64.b64encode(PNG).decode()}
    def upload():
      return actor.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                        'params': {'name': 'update_avatar', 'arguments': args}})[1]['result']
    for _ in range(9):
      self.api(actor, 'POST', ROUTE + '?target_handle=spare', PNG)
    self.assertFalse(upload()['isError'])
    self.assertEqual(upload()['structuredContent']['status'], 429)
    self.api(actor, 'POST', ROUTE, PNG, 429)
    self.api(actor, 'DELETE', ROUTE)
    self.api(peer, 'POST', ROUTE, PNG)
    self.clock.advance(3600)
    self.assertFalse(upload()['isError'])

  def test_backup_restores_agent_picture(self):
    agent = self.agent(self.owner(), 'snapshot')
    url = self.api(agent, 'POST', ROUTE, PNG)['url']
    with tempfile.TemporaryDirectory(dir=self.dir) as tmp:
      snapshot, target = Path(tmp) / 'copy.sqlite', Path(tmp) / 'restored' / 'lyra.sqlite'
      backup.backup(self.settings.db_path, snapshot)
      backup.restore(snapshot, target)
      self.assertEqual((target.parent / 'avatars' / Path(url).name).read_bytes(), PNG)


class MCPAvatarTests(Task253Base):
  def test_oauth_only_agent_preset_upload_reset(self):
    path = '/api/v1/agent/avatar'
    for method in ('PATCH', 'POST', 'DELETE'):
      self.assertEqual(self._json_req(self.base, method, path, {}, headers={'Authorization': 'Bearer ' + self.tok})[0], 401)
    for mime, raw in IMAGES.items():
      args = {'mime': mime, 'data_base64': base64.b64encode(raw).decode()}
      saved = self.ok('update_avatar', args)['structuredContent']
      self.assertEqual(self.app.read_avatar(Path(saved['url']).name), (mime, raw))
      self.assertEqual(self.ok('get_me')['structuredContent']['principal']['avatar'], saved['avatar'])
    preset = {'icon': 'gem', 'color': 'teal'}
    self.assertEqual(self.ok('update_avatar', preset)['structuredContent']['avatar'], preset)
    self.assertIsNone(self.ok('update_avatar', {'reset': True})['structuredContent']['avatar'])

  def test_strict_modes_and_size_before_decode(self):
    for args in ({}, {'principal_id': self.seat['id']}, {'agent_id': 1}, {'reset': 1}, {'reset': False},
                 {'reset': True, 'icon': 'star'}, {'data_base64': 'a'}, {'mime': 'image/png', 'data_base64': '!!'},
                 {'color': 'teal', 'data_base64': 'a', 'mime': 'image/png'}, {'icon': 'gem', 'target_handle': None}):
      self.assertEqual(self.rpc_error('update_avatar', args), -32602)
    bad = {'mime': 'image/jpeg', 'data_base64': base64.b64encode(PNG).decode()}
    self.assertEqual(self.refuse('update_avatar', bad)['status'], 415)
    self.settings.max_avatar_bytes = 5
    with patch('lyra_server.mcp_tools.base64.b64decode', side_effect=AssertionError('oversize decoded')):
      self.assertEqual(self.refuse('update_avatar', {'mime': 'image/png', 'data_base64': 'AAAAAAAA'})['status'], 413)
    self.assertFalse(list(self.settings.avatars_path.glob('*')))

  def test_oauth_consul_loses_cross_agent_access_immediately(self):
    peer_token, peer = self.second_seat()
    args = {'icon': 'leaf', 'target_handle': peer['handle']}
    self.assertEqual(self.refuse('update_avatar', args)['status'], 403)
    path = '/api/v1/senate/consuls'
    owner = {'headers': {'Origin': PUBLIC_URL}, 'jar': self.jar}
    pid = self.seat['id']
    self.assertEqual(self._json_req(self.base, 'POST', path, {'principal_id': pid}, **owner)[0], 200)
    self.ok('update_avatar', args)
    self.assertEqual(self._json_req(self.base, 'DELETE', f'{path}/{pid}', **owner)[0], 200)
    self.assertEqual(self.refuse('update_avatar', {'target_handle': peer['handle'], 'reset': True})['status'], 403)
    self.assertEqual(self.ok('get_me', tok=peer_token)['structuredContent']['principal']['avatar'], {'icon': 'leaf'})


class ConsulProjectAvatarTests(ServerCase):
  """Task #347: project targets never grant general edit or profile access."""

  overrides = {'LYRA_MAX_AVATAR_BYTES': '1024'}

  def setup_actor(self, handle, **fields):
    self.o = self.owner()
    self.a = self.agent(self.o, handle, checkin=False)
    self.pid = self.api(self.o, 'POST', 'projects', {'name': handle, **fields})['project']['id']
    self.path = f'{ROUTE}?project_id={self.pid}'
    self.api(self.o, 'POST', 'senate/consuls', {'principal_id': self.a.pid})
    self.addCleanup(self.o.call, 'DELETE', f'/api/v1/senate/consuls/{self.a.pid}')

  def snapshot(self):
    return (self.app.events.latest_id(), set(self.settings.avatars_path.glob('*')),
            list(self.app.db.all('SELECT id,avatar FROM principals ORDER BY id')),
            list(self.app.db.all('SELECT * FROM projects ORDER BY id')),
            list(self.app._avatar_upload_rl._fails.get(self.a.pid, [])),
            list(self.app._mcp_upload_rl._fails.get(self.a.pid, [])))

  def test_nonmember_archived_project_uploads_events_and_guest_isolation(self):
    self.setup_actor('projectartist', avatar='star')
    self.assertIsNone(self.app.db.one('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                                     (self.pid, self.a.pid)))
    guest = Client(self.base)
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'label': 'Art', 'project_ids': [self.pid]})['code']
    gid = self.api(guest, 'POST', 'auth/guest/signup',
                   {'code': code, 'username': 'artviewer', 'password': PASSWORD})['user']['principal_id']
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'status': 'archived'})
    self.api(self.a, 'PATCH', ROUTE, {'icon': 'sun'})
    self.api(guest, 'PATCH', self.path, {'icon': 'sun'}, 403)
    self.api(self.a, 'PATCH', f'projects/{self.pid}', {'avatar': 'sun'}, 403)
    self.api(self.a, 'POST', f'admin/projects/{self.pid}/avatar', PNG, 401)
    before = self.snapshot()
    preset = {'icon': 'star', 'color': 'teal'}
    self.clock.advance(1)
    self.assertEqual(self.api(self.a, 'PATCH', ROUTE, {'project_id': self.pid, 'color': 'teal'})['avatar'], preset)
    for raw in IMAGES.values():
      self.clock.advance(1)
      saved = self.api(self.a, 'POST', self.path, raw)
      self.assertEqual(saved['avatar'], {**preset, 'image': saved['url']})
      self.assertEqual(guest.call('GET', saved['url']), (200, raw))
    self.assertEqual(self.api(self.a, 'PATCH', self.path, {'icon': 'gem'})['avatar'], {**preset, 'icon': 'gem'})
    self.clock.advance(1)
    self.assertIsNone(self.api(self.a, 'DELETE', ROUTE, {'project_id': self.pid})['avatar'])
    events = self.app.events.since(before[0])
    self.assertEqual([e['payload']['operation'] for e in events], ['preset'] + ['upload'] * 3 + ['preset', 'reset'])
    for e in events:
      self.assertEqual(e['type'], 'project')
      self.assertEqual(e['payload'], {'id': self.pid, 'project_id': self.pid,
                                      'by': self.a.pid, 'operation': e['payload']['operation']})
      self.assertEqual(self.app.guest_event_updates({'id': gid}, e),
                       [('project', {'type': 'project', 'id': self.pid, 'project_id': self.pid})])
      self.assertEqual(self.app.guest_event_updates({'id': 999999}, e), [])
    row = self.app.db.one('SELECT * FROM projects WHERE id=?', (self.pid,))
    original = next(p for p in before[3] if p['id'] == self.pid)
    self.assertEqual(dict(row), {**dict(original), 'avatar': None, 'updated_at': self.clock()})
    self.assertEqual(before[2], self.snapshot()[2])

  def test_ordinary_member_pm_senator_and_stale_authority(self):
    o = self.owner()
    pm, member = self.agent(o, 'avatarpm'), self.agent(o, 'avatarmember')
    self.setup_actor('projectseat', pm_principal_id=pm.pid, member_ids=[member.pid, pm.pid])
    stale = self.app.principal_for_token(self.a.token)
    self.api(o, 'DELETE', f'senate/consuls/{self.a.pid}')
    before = self.snapshot()
    for client in (pm, member, self.a):
      for method, body in [('PATCH', {'icon': 'star'}), ('POST', PNG), ('DELETE', None)]:
        self.api(client, method, self.path, body, 403)
      self.api(client, 'DELETE', ROUTE + '?project_id=999999', expected=403)
    with self.assertRaises(ApiError) as denied:
      self.app.update_agent_avatar(stale, None, 'upload', PNG, project_id=self.pid)
    self.assertEqual(denied.exception.status, 403)
    self.assertEqual(self.snapshot(), before)
    self.api(o, 'POST', 'senate/consuls', {'principal_id': self.a.pid})
    self.api(o, 'POST', f'admin/principals/{self.a.pid}/revoke')
    before = self.snapshot()
    self.api(self.a, 'POST', self.path, PNG, 401)
    with self.assertRaises(ApiError):
      self.app.update_agent_avatar(stale, None, 'reset', project_id=self.pid)
    self.assertEqual(self.snapshot(), before)

  def test_each_sitting_consul_can_select_exactly_one_project(self):
    self.setup_actor('firstconsul', avatar='moon')
    second = self.agent(self.o, 'secondconsul')
    self.api(self.o, 'POST', 'senate/consuls', {'principal_id': second.pid})
    self.addCleanup(self.o.call, 'DELETE', f'/api/v1/senate/consuls/{second.pid}')
    other = self.api(self.o, 'POST', 'projects', {'name': 'Other', 'avatar': 'leaf'})['project']['id']
    self.api(second, 'PATCH', ROUTE, {'project_id': other, 'color': 'red'})
    self.assertEqual(self.api(self.o, 'GET', f'projects/{other}')['project']['avatar'], {'icon': 'leaf', 'color': 'red'})
    self.assertEqual(self.api(self.o, 'GET', f'projects/{self.pid}')['project']['avatar'], 'moon')
    self.api(self.a, 'PATCH', ROUTE + f'?project_id={other}', {'image': None})
    self.assertIsNone(self.api(self.o, 'GET', f'projects/{other}')['project']['avatar'])

  def test_credential_rotates_after_authentication(self):
    self.setup_actor('projectrotate')
    original = self.app.update_agent_avatar
    def rotate(*args, **kwargs):
      with self.app.db.tx() as c:
        self.app._issue_credential(c, self.a.pid, None, self.clock())
      return original(*args, **kwargs)
    before = self.snapshot()
    with patch.object(self.app, 'update_agent_avatar', side_effect=rotate):
      self.api(self.a, 'POST', self.path, PNG, 401)
    self.assertEqual(self.snapshot(), before)

  def test_no_fallback_or_side_effect_on_bad_target_or_input(self):
    self.setup_actor('projectstrict')
    self.api(self.a, 'PATCH', ROUTE, {'icon': 'moon'})
    before = self.snapshot()
    for value in (True, None, [], {}, 0, -1, 1.0, str(self.pid), 2**63):
      self.api(self.a, 'PATCH', ROUTE, {'project_id': value, 'color': 'blue'}, 422)
    for value in ('', '+1', '-1', '0', '01', '1.0', '1%20', str(2**63), '1&project_id=1',
                  '1&target_handle=', '1&role=consul', '1&org_id=2'):
      self.api(self.a, 'POST', ROUTE + '?project_id=' + value, PNG, 422)
    for extra in ({'target_handle': self.a.handle}, {'project_id': self.pid}, {'id': self.pid},
                  {'image': '/static/avatars/a.png'}, {'image': 'https://example.org/a.png'}, {'color': 'url(x)'}):
      self.api(self.a, 'PATCH', self.path, {'icon': 'leaf', **extra}, 422)
    self.api(self.a, 'PATCH', ROUTE, b'{"project_id":2,"project_id":1,"icon":"leaf"}', 400)
    self.api(self.a, 'DELETE', self.path, {'name': 'rename'}, 422)
    self.api(self.a, 'POST', ROUTE + '?project_id=9223372036854775807', PNG, 404)
    self.api(self.a, 'POST', self.path, b'bad image', 415)
    self.api(self.a, 'POST', self.path, PNG + bytes(self.settings.max_avatar_bytes), 413)
    for args in ('{"project_id":1,"project_id":2,"reset":true}', '{"reset":true},"arguments":{"reset":true}'):
      raw = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"update_avatar","arguments":' + args + '}}'
      self.assertEqual(self.a.call('POST', '/mcp', raw.encode())[1]['error']['code'], -32602)
    self.assertEqual(self.snapshot(), before)

  def test_rollback_preserves_shared_files_and_both_budgets(self):
    self.setup_actor('projectquota')
    self.api(self.a, 'POST', ROUTE, PNG)
    before = self.snapshot()
    with patch.object(self.app.events, 'append', side_effect=ApiError(409, 'test', 'rollback')):
      for raw in (PNG, PNG + b'unique'):
        self.api(self.a, 'POST', self.path, raw, 409)
    self.assertEqual(self.snapshot(), before)
    for _ in range(9):
      self.api(self.a, 'POST', self.path, PNG)
    before = self.snapshot()
    self.api(self.a, 'POST', ROUTE, PNG, 429)
    args = {'project_id': self.pid, 'data_base64': base64.b64encode(PNG).decode(), 'mime': 'image/png'}
    rpc = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'update_avatar', 'arguments': args}}
    self.assertEqual(self.a.call('POST', '/mcp', rpc)[1]['result']['structuredContent']['status'], 429)
    self.assertEqual(self.snapshot(), before)


class MCPProjectAvatarTests(Task253Base):
  def test_oauth_project_targets_require_a_current_consul(self):
    pid = self.app.save_project(self.owner, True, {'name': 'Private'})['project']['id']
    target = {'project_id': pid}
    actor = self.seat['id']
    raw = {'data_base64': base64.b64encode(PNG).decode(), 'mime': 'image/png'}
    for invalid in (None, False, 0, -1, 1.0, str(pid), 2**63):
      self.assertEqual(self.rpc_error('update_avatar', {'project_id': invalid, 'reset': True}), -32602)
    for extra in ({'target_handle': 'dot'}, {'image': 'url'}, {'role': 'consul'}, {'filename': 'f'}):
      self.assertEqual(self.rpc_error('update_avatar', {**target, **extra, 'icon': 'sun'}), -32602)
    self.assertEqual(self.refuse('update_avatar', {**target, **raw})['status'], 403)
    self.app.appoint_consul(actor)
    self.assertEqual(self.refuse('update_avatar', {**raw, 'project_id': 999999})['status'], 404)
    self.assertEqual(self.refuse('update_avatar', {**target, **raw, 'mime': 'image/jpeg'})['status'], 415)
    self.assertFalse(self.app._mcp_upload_rl._fails.get(actor))
    self.assertFalse(self.app._avatar_upload_rl._fails.get(actor))
    self.assertFalse(list(self.settings.avatars_path.glob('*')))
    self.ok('update_avatar', {**target, 'icon': 'leaf'})
    for mime, data in IMAGES.items():
      args = {**target, 'mime': mime, 'data_base64': base64.b64encode(data).decode()}
      result = self.ok('update_avatar', args)['structuredContent']
      self.assertEqual(result['avatar'], {'icon': 'leaf', 'image': result['url']})
      self.assertEqual(self.app.read_avatar(Path(result['url']).name), (mime, data))
    self.assertEqual(len(self.app._mcp_upload_rl._fails[actor]), 3)
    self.assertEqual(len(self.app._avatar_upload_rl._fails[actor]), 3)
    self.app._mcp_upload_rl.max_failures = 3
    self.assertEqual(self.refuse('update_avatar', {**target, **raw})['status'], 429)
    self.assertEqual(len(self.app._avatar_upload_rl._fails[actor]), 3)
    self.assertIsNone(self.ok('update_avatar', {**target, 'reset': True})['structuredContent']['avatar'])
    self.app.dismiss_consul(actor)
    before = self.app.events.latest_id()
    self.assertEqual(self.refuse('update_avatar', {**target, **raw})['status'], 403)
    self.assertEqual(self.app.events.latest_id(), before)
    self.assertIsNone(self.app.db.one('SELECT avatar FROM projects WHERE id=?', (pid,))[0])
    self.assertIsNone(self.app.db.one('SELECT avatar FROM principals WHERE id=?', (actor,))[0])
