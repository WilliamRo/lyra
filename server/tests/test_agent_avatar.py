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
