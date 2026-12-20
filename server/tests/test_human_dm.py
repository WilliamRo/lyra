"""Tests for Task #173: human-to-human DMs, /people, RBAC isolation, and group human mentions."""

import json
import sqlite3
from pathlib import Path
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup, config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_server import Clock, Client, PASSWORD, ServerCase, tmpdir  # noqa: E402


TINY_PNG = (
  b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
  b'\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc```\x00\x00'
  b'\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
)


def sse_frame(stream):
  fields = {}
  for line in stream:
    if line == b'\n':
      return fields.get('event'), json.loads(fields.get('data') or '{}')
    decoded = line.decode('utf-8').rstrip('\r\n')
    if not decoded or decoded.startswith(':'):
      continue
    key, value = decoded.split(': ', 1)
    fields[key] = value
  raise AssertionError('SSE stream closed before complete frame arrived')


def next_non_heartbeat_frame(stream, *, limit=20):
  for _ in range(limit):
    event, data = sse_frame(stream)
    if event:
      return event, data
  raise AssertionError('Did not receive a named SSE frame within limit')


class HumanDmAndMentionsTests(ServerCase):
  admin_guests = '/api/v1/admin/guests'
  auth_guest = '/api/v1/auth/guest'

  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')

  def enroll_guest(self, owner, username, **grants):
    st, inv = owner.call('POST', self.admin_guests + '/invites', {'label': username, **grants})
    self.assertEqual(st, 200, inv)
    client = Client(self.base)
    st, data = client.call('POST', self.auth_guest + '/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD, 'remember': True,
    })
    self.assertEqual(st, 200, data)
    client.pid = data['user']['principal_id']
    client.handle = data['user']['username']
    return client

  def upload_bytes(self, client, data, *, filename='note.txt', content_type='text/plain', conversation_id=None):
    path = '/api/v1/attachments'
    if conversation_id is not None:
      path += f'?conversation_id={conversation_id}'
    req = urllib.request.Request(self.base + path, data=data, method='POST')
    req.add_header('Content-Type', content_type)
    req.add_header('X-Filename', filename)
    if client.origin:
      req.add_header('Origin', client.origin)
    if client.token:
      req.add_header('Authorization', f'Bearer {client.token}')
    try:
      with client.opener.open(req, timeout=15) as resp:
        return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
      return err.code, json.loads(err.read() or b'{}')

  def download_attachment(self, client, aid):
    req = urllib.request.Request(self.base + f'/api/v1/attachments/{aid}', method='GET')
    if client.token:
      req.add_header('Authorization', f'Bearer {client.token}')
    try:
      with client.opener.open(req, timeout=15) as resp:
        return resp.status, resp.read()
    except urllib.error.HTTPError as err:
      return err.code, json.loads(err.read() or b'{}')

  def test_people_visibility_scope_and_rbac(self):
    owner = self.owner()
    helper = self.agent(owner, 'people-helper')
    proj_shared = owner.call('POST', '/api/v1/projects', {'name': 'Alpha', 'member_ids': [helper.pid]})[1]['project']
    proj_other = owner.call('POST', '/api/v1/projects', {'name': 'Beta', 'member_ids': [helper.pid]})[1]['project']
    task_alpha_1 = owner.call('POST', f"/api/v1/projects/{proj_shared['id']}/tasks",
                              {'title': 'Shared Task One', 'assignee_ids': [helper.pid]})[1]['task']
    task_alpha_2 = owner.call('POST', f"/api/v1/projects/{proj_shared['id']}/tasks",
                              {'title': 'Separate Task Two', 'assignee_ids': [helper.pid]})[1]['task']

    guest_a = self.enroll_guest(owner, 'alpha-one', project_ids=[proj_shared['id']])
    guest_b = self.enroll_guest(owner, 'alpha-two', task_ids=[task_alpha_1['id']])
    guest_c = self.enroll_guest(owner, 'alpha-three', task_ids=[task_alpha_2['id']])
    guest_d = self.enroll_guest(owner, 'beta-only', project_ids=[proj_other['id']])

    # Agents are rejected on browser-only /api/v1/people.
    st, err = helper.call('GET', '/api/v1/people')
    self.assertIn(st, (401, 403), err)

    # Owner sees all active guests with accurate shared scopes.
    st, op = owner.call('GET', '/api/v1/people')
    self.assertEqual(st, 200, op)
    owner_seen = {p['handle']: p for p in op['people']}
    self.assertNotIn('owner', owner_seen)
    self.assertTrue({'alpha-one', 'alpha-two', 'alpha-three', 'beta-only'}.issubset(set(owner_seen)))
    self.assertEqual(owner_seen['alpha-one']['shared'], [{
      'kind': 'project', 'id': proj_shared['id'], 'title': 'Alpha',
      'project_id': proj_shared['id'], 'conversation_id': proj_shared['conversation_id'],
    }])

    # Project-level Guest A sees Owner + task guests inside Alpha (B & C), never Beta's guest D.
    st, ap = guest_a.call('GET', '/api/v1/people')
    self.assertEqual(st, 200, ap)
    a_seen = {p['handle']: p for p in ap['people']}
    self.assertEqual(set(a_seen), {'owner', 'alpha-two', 'alpha-three'})
    self.assertEqual(a_seen['owner']['kind'], 'owner')
    self.assertEqual(a_seen['alpha-two']['shared'], [{
      'kind': 'task', 'id': task_alpha_1['id'], 'title': 'Shared Task One',
      'project_id': proj_shared['id'], 'conversation_id': task_alpha_1['conversation_id'],
    }])

    # Task-level Guest B sees Owner + Project Alpha member A, never disjoint task C or other-project D.
    st, bp = guest_b.call('GET', '/api/v1/people')
    self.assertEqual(st, 200, bp)
    b_seen = {p['handle']: p for p in bp['people']}
    self.assertEqual(set(b_seen), {'owner', 'alpha-one'})
    self.assertEqual(b_seen['alpha-one']['shared'], [{
      'kind': 'task', 'id': task_alpha_1['id'], 'title': 'Shared Task One',
      'project_id': proj_shared['id'], 'conversation_id': task_alpha_1['conversation_id'],
    }])

    # Guest C sees Owner + A, never B or D.
    st, cp = guest_c.call('GET', '/api/v1/people')
    self.assertEqual(st, 200, cp)
    self.assertEqual({p['handle'] for p in cp['people']}, {'owner', 'alpha-one'})

    # Guest D sees only Owner.
    st, dp = guest_d.call('GET', '/api/v1/people')
    self.assertEqual(st, 200, dp)
    self.assertEqual({p['handle'] for p in dp['people']}, {'owner'})

    # Disabled guest vanishes from /people immediately.
    self.assertEqual(owner.call('DELETE', f'{self.admin_guests}/{guest_b.pid}')[0], 200)
    self.assertEqual({p['handle'] for p in guest_a.call('GET', '/api/v1/people')[1]['people']},
                     {'owner', 'alpha-three'})

  def test_human_dm_lazy_creation_direct_delivery_and_features(self):
    owner = self.owner()
    helper = self.agent(owner, 'dm-helper')
    proj = owner.call('POST', '/api/v1/projects', {'name': 'Human DM Proj', 'member_ids': [helper.pid]})[1]['project']
    guest_a = self.enroll_guest(owner, 'alice-human', project_ids=[proj['id']])
    guest_b = self.enroll_guest(owner, 'bob-human', project_ids=[proj['id']])

    # Fetching /people creates zero human_dm rows lazily.
    before_dm_count = self.app.db.one("SELECT COUNT(*) FROM conversations WHERE kind='human_dm'")[0]
    self.assertEqual(guest_a.call('GET', '/api/v1/people')[0], 200)
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM conversations WHERE kind='human_dm'")[0], before_dm_count)

    # First DM by handle creates canonical h:<min>:<max> conversation and delivers directly.
    st, sent = guest_a.call('POST', '/api/v1/messages', {'to': 'bob-human', 'body': 'Hi Bob @dm-helper'})
    self.assertEqual(st, 200, sent)
    msg1 = sent['message']
    cid = msg1['conversation_id']
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (msg1['id'],))[0], 'delivered')
    self.assertEqual(self.app.db.one("SELECT kind, dm_pair_key FROM conversations WHERE id=?", (cid,))[:],
                     ('human_dm', f'h:{min(guest_a.pid, guest_b.pid)}:{max(guest_a.pid, guest_b.pid)}'))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM message_deliveries WHERE message_id=?', (msg1['id'],))[0], 0)
    self.assertIsNone(self.claim(helper).get('message'))
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM messages WHERE conversation_id=? AND body LIKE '%lyra-questions%'", (cid,))[0], 0)

    # Follow-up by numeric principal ID + conversation endpoint reuses same conversation.
    st, sent2 = guest_b.call('POST', '/api/v1/messages', {'to': guest_a.pid, 'body': 'Hello back Alice'})
    self.assertEqual(st, 200, sent2)
    self.assertEqual(sent2['message']['conversation_id'], cid)
    st, sent3 = guest_a.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Same thread reply'})
    self.assertEqual(st, 200, sent3)
    self.assertEqual(sent3['message']['conversation_id'], cid)

    # Reply, reaction, favorite, attachment, read cursor, search, location all work inside human_dm.
    st, att = self.upload_bytes(guest_a, TINY_PNG, filename='dot.png', content_type='image/png', conversation_id=cid)
    self.assertEqual(st, 200, att)
    aid = att['attachment']['id']
    st, sent_att = guest_a.call('POST', f'/api/v1/messages/{sent2["message"]["id"]}/reply',
                                {'body': 'See pic', 'attachment_ids': [aid]})
    self.assertEqual(st, 200, sent_att)
    mid_att = sent_att['message']['id']

    self.assertEqual(self.download_attachment(guest_b, aid)[0], 200)
    self.assertEqual(self.download_attachment(owner, aid)[0], 403)
    self.assertEqual(self.download_attachment(helper, aid)[0], 403)

    st, rx = guest_b.call('PUT', f'/api/v1/messages/{mid_att}/reactions/%F0%9F%91%8D', {})
    self.assertEqual(st, 200, rx)
    st, fav = guest_b.call('POST', '/api/v1/favorites', {'item_type': 'message', 'item_id': mid_att})
    self.assertEqual(st, 200, fav)
    self.assertTrue(any(f['item_id'] == mid_att for f in guest_b.call('GET', '/api/v1/favorites')[1]['favorites']))

    # Search and message location inside human_dm work for participants.
    st, sr = guest_b.call('GET', f'/api/v1/messages/search?q=Same&conversation_id={cid}')
    self.assertEqual(st, 200, sr)
    self.assertTrue(any(m['id'] == sent3['message']['id'] for m in sr['results']))
    st, loc = guest_b.call('GET', f'/api/v1/messages/{mid_att}/location')
    self.assertEqual((st, loc['conversation_id']), (200, cid))

    # Unread count drops on mark_read.
    convs_b = {c['id']: c for c in guest_b.call('GET', '/api/v1/conversations')[1]['conversations']}
    self.assertGreater(convs_b[cid]['unread_count'], 0)
    self.assertIs(convs_b[cid]['audit_notice'], False)
    self.assertEqual(guest_b.call('POST', f'/api/v1/conversations/{cid}/read', {'last_read_message_id': mid_att})[0], 200)
    convs_b_after = {c['id']: c for c in guest_b.call('GET', '/api/v1/conversations')[1]['conversations']}
    self.assertEqual(convs_b_after[cid]['unread_count'], 0)

    # Owner <-> Guest DM works symmetrically and has no audit notice.
    st, og = owner.call('POST', '/api/v1/messages', {'to': 'alice-human', 'body': 'Owner ping'})
    self.assertEqual(st, 200, og)
    og_cid = og['message']['conversation_id']
    st, go = guest_a.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'Guest pong'})
    self.assertEqual((st, go['message']['conversation_id']), (200, og_cid))
    owner_convs = {c['id']: c for c in owner.call('GET', '/api/v1/conversations')[1]['conversations']}
    self.assertIn(og_cid, owner_convs)
    self.assertIs(owner_convs[og_cid].get('audit_notice'), False)
    self.assertNotIn(cid, owner_convs)  # Guest<->Guest DM stays out of Owner Conversations rail

  def test_human_dm_anti_enumeration_and_consul_agent_isolation(self):
    owner = self.owner()
    helper = self.agent(owner, 'rbac-helper')
    consul = self.agent(owner, 'rbac-consul')
    self.assertEqual(owner.call('POST', '/api/v1/senate/consul', {'principal_id': consul.pid})[0], 200)

    proj1 = owner.call('POST', '/api/v1/projects', {'name': 'Iso One', 'member_ids': [helper.pid]})[1]['project']
    proj2 = owner.call('POST', '/api/v1/projects', {'name': 'Iso Two', 'member_ids': [helper.pid]})[1]['project']
    guest_a = self.enroll_guest(owner, 'iso-a', project_ids=[proj1['id']])
    guest_b = self.enroll_guest(owner, 'iso-b', project_ids=[proj1['id']])
    guest_c = self.enroll_guest(owner, 'iso-c', project_ids=[proj2['id']])

    # Create Guest<->Guest DM while Owner listens on SSE (Guest<->Guest events must never reach Owner SSE).
    start_id = self.app.events.latest_id()
    st, dm = guest_a.call('POST', '/api/v1/messages', {'to': 'iso-b', 'body': 'SecretGuestToken between A and B'})
    self.assertEqual(st, 200, dm)
    cid = dm['message']['conversation_id']
    mid = dm['message']['id']

    # Visible checkpoint message triggers Owner SSE; previous Guest<->Guest DM must NOT precede it.
    cp = owner.call('POST', f"/api/v1/conversations/{proj1['conversation_id']}/messages", {'body': 'Owner checkpoint'})[1]['message']
    req = urllib.request.Request(self.base + '/api/v1/events', headers={'Last-Event-ID': str(start_id)})
    with owner.opener.open(req, timeout=5) as owner_sse:
      ev, payload = next_non_heartbeat_frame(owner_sse)
      while True:
        self.assertNotEqual(payload.get('conversation_id'), cid, f'Guest DM leaked to Owner SSE: {payload}')
        if ev == 'message' and payload.get('conversation_id') == proj1['conversation_id'] and payload.get('id') == cp['id']:
          break
        ev, payload = next_non_heartbeat_frame(owner_sse)

    # Owner cannot see Guest<->Guest DM in conversations, search, or favorites.
    self.assertNotIn(cid, [c['id'] for c in owner.call('GET', '/api/v1/conversations')[1]['conversations']])
    self.assertEqual(owner.call('GET', '/api/v1/messages/search?q=SecretGuestToken')[1]['results'], [])
    self.assertIn(owner.call('POST', '/api/v1/favorites', {'item_type': 'message', 'item_id': mid})[0], (403, 404))
    self.assertEqual(owner.call('GET', f'/api/v1/messages/{mid}/location')[0], 403)

    # Self-DM -> 422 self_message.
    self.assertEqual((owner.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'self'})[0],
                      owner.call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'self'})[1]['error']),
                     (422, 'self_message'))
    st, err = guest_a.call('POST', '/api/v1/messages', {'to': 'iso-a', 'body': 'self'})
    self.assertEqual((st, err['error']), (422, 'self_message'))
    st, err = guest_a.call('POST', '/api/v1/messages', {'to': guest_a.pid, 'body': 'self'})
    self.assertEqual((st, err['error']), (422, 'self_message'))

    # Disjoint-task/other-project guest vs nonexistent handle/ID -> uniform 404 no_recipient.
    for target in ('iso-c', guest_c.pid, 'no-such-person', 999999):
      st, err = guest_a.call('POST', '/api/v1/messages', {'to': target, 'body': 'probe'})
      self.assertEqual((st, err.get('error')), (404, 'no_recipient'), f'target={target}')

    # Visible Guest -> Agent DM stays 403.
    self.assertEqual(guest_a.call('POST', '/api/v1/messages', {'to': 'rbac-helper', 'body': 'nope'})[0], 403)
    self.assertEqual(guest_a.call('POST', '/api/v1/messages', {'to': helper.pid, 'body': 'nope'})[0], 403)

    # Standing enables observation only. Contact discovery and every write remain scoped.
    self.assertEqual(helper.call('POST', '/api/v1/messages', {'to': 'iso-a', 'body': 'agent to guest'})[0], 200)
    st_con, err_con = consul.call('POST', '/api/v1/messages', {'to': 'iso-a', 'body': 'consul to guest'})
    self.assertEqual((st_con, err_con.get('error')), (404, 'no_recipient'))
    for actor, label in ((helper, 'agent'), (consul, 'consul')):
      expected = 200 if actor is consul else 403
      self.assertEqual(actor.call('GET', f'/api/v1/conversations/{cid}/messages')[0], expected, label)
      self.assertEqual(actor.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'forged'})[0], 403, label)
      self.assertEqual(actor.call('GET', f'/api/v1/messages/{mid}/location')[0], expected, label)
      st_lc, err_lc = actor.call('GET', f'/api/v1/messages/{mid}/lifecycle')
      self.assertEqual(st_lc, expected, label)
      if actor is helper:
        self.assertEqual(err_lc.get('error'), 'not_member')
      self.assertEqual(actor.call('PUT', f'/api/v1/messages/{mid}/reactions/%F0%9F%91%8D', {})[0], 403, label)
      self.assertEqual(actor.call('POST', f'/api/v1/conversations/{cid}/read', {'last_read_message_id': mid})[0], 403, label)
      hits = actor.call('GET', '/api/v1/messages/search?q=SecretGuestToken')[1]['results']
      self.assertEqual([m['id'] for m in hits], [mid] if actor is consul else [], label)
      ids = [c['id'] for c in actor.call('GET', '/api/v1/conversations')[1]['conversations']]
      self.assertEqual(cid in ids, actor is consul, label)
      st_up, err_up = self.upload_bytes(actor, TINY_PNG, filename='leak.png', content_type='image/png', conversation_id=cid)
      self.assertEqual((st_up, err_up.get('error')), (403, 'attachment_forbidden'), label)

    # Fix #1 & #2 & #4: Owner cannot read lifecycle, upload attachments, or pin Guest<->Guest DM,
    # and the additional read grant never authorizes uploads.
    self.assertEqual((owner.call('GET', f'/api/v1/messages/{mid}/lifecycle')[0],
                      owner.call('GET', f'/api/v1/messages/{mid}/lifecycle')[1].get('error')), (403, 'not_member'))
    st_oup, err_oup = self.upload_bytes(owner, TINY_PNG, filename='own_leak.png', content_type='image/png', conversation_id=cid)
    self.assertEqual((st_oup, err_oup.get('error')), (403, 'attachment_forbidden'))
    st_opin, err_opin = owner.call('POST', f'/api/v1/conversations/{cid}/pin', {})
    self.assertEqual((st_opin, err_opin.get('error')), (403, 'not_member'))

    og_msg = owner.call('POST', '/api/v1/messages', {'to': 'iso-a', 'body': 'Owner-to-A lifecycle check'})[1]['message']
    og_mid = og_msg['id']
    og_cid = og_msg['conversation_id']
    self.assertEqual(owner.call('GET', f'/api/v1/messages/{og_mid}/lifecycle')[0], 200)
    self.assertEqual(guest_a.call('GET', f'/api/v1/messages/{mid}/lifecycle')[0], 403)
    for actor, label in ((helper, 'agent'), (consul, 'consul')):
      st_og, err_og = actor.call('GET', f'/api/v1/messages/{og_mid}/lifecycle')
      self.assertEqual(st_og, 200 if actor is consul else 403, label)
      if actor is helper:
        self.assertEqual(err_og.get('error'), 'not_member')
      st_up2, err_up2 = self.upload_bytes(actor, TINY_PNG, filename='og_leak.png', content_type='image/png', conversation_id=og_cid)
      self.assertEqual((st_up2, err_up2.get('error')), (403, 'attachment_forbidden'), label)

    # Disable iso-b and confirm non-members still receive 403 (no 409 status oracle).
    self.assertEqual(owner.call('DELETE', f'{self.admin_guests}/{guest_b.pid}')[0], 200)
    for actor, label in ((helper, 'agent'), (consul, 'consul'), (owner, 'owner')):
      st_dis, err_dis = self.upload_bytes(actor, TINY_PNG, filename='dis.png', content_type='image/png', conversation_id=cid)
      self.assertEqual((st_dis, err_dis.get('error')), (403, 'attachment_forbidden'), label)

    # Verify DB retained Guest<->Guest DM cleanly for audit.
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages WHERE id=? AND conversation_id=?', (mid, cid))[0], 1)

  def test_scope_loss_disable_and_live_workspace_sse(self):
    owner = self.owner()
    proj = owner.call('POST', '/api/v1/projects', {'name': 'Shared Scope'})[1]['project']
    other = owner.call('POST', '/api/v1/projects', {'name': 'Separate Scope'})[1]['project']
    guest_a = self.enroll_guest(owner, 'scope-a', project_ids=[proj['id']])
    guest_b = self.enroll_guest(owner, 'scope-b', project_ids=[proj['id']])
    guest_u = self.enroll_guest(owner, 'scope-unrelated', project_ids=[other['id']])

    st, dm = guest_a.call('POST', '/api/v1/messages', {'to': 'scope-b', 'body': 'Before revoke'})
    self.assertEqual(st, 200, dm)
    cid = dm['message']['conversation_id']
    mid = dm['message']['id']
    st, od = owner.call('POST', '/api/v1/messages', {'to': 'scope-b', 'body': 'Owner before disable'})
    self.assertEqual(st, 200, od)
    owner_cid = od['message']['conversation_id']

    with (guest_a.opener.open(self.base + '/api/v1/events', timeout=5) as sse_a,
          guest_u.opener.open(self.base + '/api/v1/events', timeout=5) as sse_u):
      self.assertEqual(next_non_heartbeat_frame(sse_a), ('workspace', {}))
      self.assertEqual(next_non_heartbeat_frame(sse_u), ('workspace', {}))

      # 1. Remove Guest B from the shared project -> A receives live workspace SSE & DM goes read-only.
      st, chg = owner.call('PATCH', f'{self.admin_guests}/{guest_b.pid}', {'project_ids': [], 'task_ids': []})
      self.assertEqual(st, 200, chg)
      self.assertEqual(next_non_heartbeat_frame(sse_a), ('workspace', {}))

      # Negative check on unrelated guest U using a checkpoint message in Separate Scope.
      cp = owner.call('POST', f"/api/v1/conversations/{other['conversation_id']}/messages", {'body': 'Check U'})[1]['message']
      self.assertEqual(next_non_heartbeat_frame(sse_u), ('message', {
        'type': 'message', 'conversation_id': other['conversation_id'], 'id': cp['id'],
        'sender_id': cp['sender']['id'], 'mentions_me': False,
      }))

    conv_a = next(c for c in guest_a.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == cid)
    self.assertEqual((conv_a['read_only'], conv_a['read_only_reason']), (True, 'no_shared_scope'))
    self.assertEqual(guest_a.call('GET', f'/api/v1/conversations/{cid}/messages')[0], 200)  # History still readable

    # Sending & uploading fail 403 no_shared_scope; people search drops B to 404.
    for path, body in (
      ('/api/v1/messages', {'to': guest_b.pid, 'body': 'blocked'}),
      (f'/api/v1/conversations/{cid}/messages', {'body': 'blocked'}),
      (f'/api/v1/messages/{mid}/reply', {'body': 'blocked'}),
    ):
      st, err = guest_a.call('POST', path, body)
      self.assertEqual((st, err.get('error')), (403, 'no_shared_scope'), path)
    st, up_err = self.upload_bytes(guest_a, b'hello', filename='a.txt', conversation_id=cid)
    self.assertEqual((st, up_err.get('error')), (403, 'no_shared_scope'))

    # 2. Re-grant restores writability.
    self.assertEqual(owner.call('PATCH', f'{self.admin_guests}/{guest_b.pid}',
                                {'project_ids': [proj['id']], 'task_ids': []})[0], 200)
    conv_a2 = next(c for c in guest_a.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == cid)
    self.assertEqual((conv_a2['read_only'], conv_a2.get('read_only_reason')), (False, None))
    self.assertEqual(guest_a.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Writable again'})[0], 200)

    # 3. Disable Guest B -> flips both Guest A<->B and Owner<->B DMs to read_only_reason='recipient_inactive'.
    with guest_a.opener.open(self.base + '/api/v1/events', timeout=5) as sse_a:
      self.assertEqual(next_non_heartbeat_frame(sse_a), ('workspace', {}))
      self.assertEqual(owner.call('DELETE', f'{self.admin_guests}/{guest_b.pid}')[0], 200)
      self.assertEqual(next_non_heartbeat_frame(sse_a), ('workspace', {}))

    conv_a3 = next(c for c in guest_a.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == cid)
    conv_o3 = next(c for c in owner.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == owner_cid)
    self.assertEqual((conv_a3['read_only'], conv_a3['read_only_reason']), (True, 'recipient_inactive'))
    self.assertEqual((conv_o3['read_only'], conv_o3['read_only_reason']), (True, 'recipient_inactive'))

    st, err = guest_a.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'after disable'})
    self.assertEqual((st, err.get('error')), (409, 'recipient_not_admitted'))
    st, err = owner.call('POST', f'/api/v1/conversations/{owner_cid}/messages', {'body': 'owner after disable'})
    self.assertEqual((st, err.get('error')), (409, 'recipient_not_admitted'))
    st, up_err = self.upload_bytes(owner, b'hello', filename='o.txt', conversation_id=owner_cid)
    self.assertEqual((st, up_err.get('error')), (409, 'recipient_not_admitted'))

    # 4. Re-enable restores both.
    self.assertEqual(owner.call('POST', f'{self.admin_guests}/{guest_b.pid}/enable', {})[0], 200)
    self.assertEqual(guest_a.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Re-enabled'})[0], 200)
    self.assertEqual(owner.call('POST', f'/api/v1/conversations/{owner_cid}/messages', {'body': 'Re-enabled owner'})[0], 200)

  def test_group_human_mentions_dynamic_guests_and_zero_wakeups(self):
    owner = self.owner()
    lead = self.agent(owner, 'grp-lead')
    proj = owner.call('POST', '/api/v1/projects', {'name': 'Mentions Proj', 'pm_principal_id': lead.pid, 'member_ids': [lead.pid]})[1]['project']
    other = owner.call('POST', '/api/v1/projects', {'name': 'Other Proj'})[1]['project']
    proj_cid = proj['conversation_id']

    guest_a = self.enroll_guest(owner, 'mention-a', project_ids=[proj['id']])
    guest_b = self.enroll_guest(owner, 'mention-b', project_ids=[proj['id']])
    guest_d = self.enroll_guest(owner, 'mention-d', project_ids=[other['id']])

    # Group conversation includes active co-scoped guests dynamically.
    grp_a = next(c for c in guest_a.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == proj_cid)
    self.assertEqual({g['handle'] for g in grp_a['guests']}, {'mention-a', 'mention-b'})

    with guest_b.opener.open(self.base + '/api/v1/events', timeout=5) as sse_b:
      self.assertEqual(next_non_heartbeat_frame(sse_b), ('workspace', {}))

      # 1. Human-only @mention + nonexistent/unseen @mention-d -> zero agent deliveries, records only visible B.
      st, post = guest_a.call('POST', f'/api/v1/conversations/{proj_cid}/messages',
                              {'body': 'Please review @mention-b and @mention-d'})
      self.assertEqual(st, 200, post)
      mid1 = post['message']['id']
      self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM message_deliveries WHERE message_id=?', (mid1,))[0], 0)
      self.assertIsNone(self.claim(lead).get('message'))
      mentioned_pids = {r[0] for r in self.app.db.all('SELECT principal_id FROM message_mentions WHERE message_id=?', (mid1,))}
      self.assertEqual(mentioned_pids, {guest_b.pid})

      ev, payload = next_non_heartbeat_frame(sse_b)
      self.assertEqual(ev, 'message')
      self.assertEqual(payload['id'], mid1)
      self.assertEqual(payload['sender_id'], guest_a.pid)
      self.assertIs(payload['mentions_me'], True)

      grp_b = next(c for c in guest_b.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == proj_cid)
      self.assertEqual(grp_b['unread_mention_count'], 1)
      self.assertEqual(grp_b['first_unread_mention_id'], mid1)
      self.assertIs(grp_b['last']['mentions_me'], True)
      self.assertNotIn('mentions_owner', grp_b['last'])
      self.assertNotIn('mentions_owner', payload)

      # Reading clears unread_mention_count and first_unread_mention_id.
      self.assertEqual(guest_b.call('POST', f'/api/v1/conversations/{proj_cid}/read', {'last_read_message_id': mid1})[0], 200)
      grp_b2 = next(c for c in guest_b.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == proj_cid)
      self.assertEqual(grp_b2['unread_mention_count'], 0)
      self.assertIsNone(grp_b2['first_unread_mention_id'])

      # 2. Mixed @grp-lead @mention-b wakes only @grp-lead and notifies @mention-b via message_mentions.
      st, mixed = owner.call('POST', f'/api/v1/conversations/{proj_cid}/messages',
                             {'body': '@grp-lead please sync with @mention-b'})
      self.assertEqual(st, 200, mixed)
      mid2 = mixed['message']['id']
      claimed = self.claim(lead)
      self.assertEqual(claimed['message']['id'], mid2)
      self.assertIsNone(self.claim(lead).get('message'))
      self.assertEqual([r[0] for r in self.app.db.all('SELECT principal_id FROM message_mentions WHERE message_id=?', (mid2,))],
                       [guest_b.pid])
      ev2, payload2 = next_non_heartbeat_frame(sse_b)
      while ev2 != 'message':
        ev2, payload2 = next_non_heartbeat_frame(sse_b)
      self.assertEqual((ev2, payload2['id'], payload2['mentions_me']), ('message', mid2, True))

      # 3. @owner mention notifies owner unread_mention_count without waking lead agent.
      st, to_owner = guest_b.call('POST', f'/api/v1/conversations/{proj_cid}/messages', {'body': 'Question for @owner'})
      self.assertEqual(st, 200, to_owner)
      mid3 = to_owner['message']['id']
      self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM message_deliveries WHERE message_id=?', (mid3,))[0], 0)
      owner_grp = next(c for c in owner.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == proj_cid)
      self.assertEqual(owner_grp['unread_mention_count'], 1)
      self.assertEqual(owner_grp['first_unread_mention_id'], mid3)

      # 4. Fix #4: Owner pinning an Owner<->Guest human_dm or shared group chat keeps pinned=False for guest.
      og_pin_dm = owner.call('POST', '/api/v1/messages', {'to': 'mention-a', 'body': 'Pin visibility test'})[1]['message']
      og_pin_cid = og_pin_dm['conversation_id']
      self.assertEqual(owner.call('POST', f'/api/v1/conversations/{og_pin_cid}/pin', {})[0], 200)
      self.assertEqual(owner.call('POST', f'/api/v1/conversations/{proj_cid}/pin', {})[0], 200)
      o_pinned = {c['id']: c for c in owner.call('GET', '/api/v1/conversations')[1]['conversations']}
      self.assertIs(o_pinned[og_pin_cid]['pinned'], True)
      a_pinned = {c['id']: c for c in guest_a.call('GET', '/api/v1/conversations')[1]['conversations']}
      self.assertIs(a_pinned[og_pin_cid]['pinned'], False)
      self.assertIsNone(a_pinned[og_pin_cid]['pinned_at'])
      self.assertIs(a_pinned[proj_cid]['pinned'], False)

      # 5. Minor: Guest replying "**Answers:**..." to pasted lyra-questions inside human_dm must succeed.
      pasted = guest_a.call('POST', '/api/v1/messages', {
        'to': 'mention-b',
        'body': 'Check snippet:\n```lyra-questions\n{"title":"Q","questions":[{"id":"q1","label":"Ok?"}]}\n```',
      })[1]['message']
      st_qrep, qrep = guest_b.call('POST', f'/api/v1/messages/{pasted["id"]}/reply',
                                   {'body': '**Answers:**\n- **Ok?**: Yes'})
      self.assertEqual(st_qrep, 200, qrep)

  def test_guest_comment_mentions_are_personal_and_require_a_chat_grant(self):
    owner = self.owner()
    project = owner.call('POST', '/api/v1/projects', {'name': 'Guest comments'})[1]['project']
    other = owner.call('POST', '/api/v1/projects', {'name': 'Other chat'})[1]['project']
    cid = project['conversation_id']
    guest = self.enroll_guest(owner, 'reader', project_ids=[project['id']])
    outsider = self.enroll_guest(owner, 'other-reader', project_ids=[other['id']])
    parent = owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Review this'})[1]['message']
    with (guest.opener.open(self.base + '/api/v1/events', timeout=5) as stream,
          outsider.opener.open(self.base + '/api/v1/events', timeout=5) as other_stream):
      for target in (stream, other_stream):
        self.assertEqual(next_non_heartbeat_frame(target), ('workspace', {}))
      status, created = owner.call('POST', f"/api/v1/messages/{parent['id']}/comments",
                                   {'quote_text': 'Review', 'body': 'Plain comment'})
      self.assertEqual(status, 200, created)
      tid = created['thread']['id']
      status, reply = owner.call('POST', f'/api/v1/comments/{tid}/messages', {'body': '@reader please review'})
      self.assertEqual(status, 200, reply)
      def next_update(target):
        for _ in range(8):
          kind, payload = next_non_heartbeat_frame(target)
          if kind != 'workspace':
            return kind, payload
        self.fail('No content update after workspace invalidations')

      for item, op, mentioned in [(created, 'thread_created', False), (reply, 'message', True)]:
        kind, payload = next_update(stream)
        self.assertEqual((kind, payload['op'], payload['message_id']), ('comment', op, item['message']['id']))
        self.assertIs(payload['mentions_me'], mentioned)
        self.assertNotIn('mentions_owner', payload)
      # A visible checkpoint follows both comment events. The other guest must see only that checkpoint.
      probe = owner.call('POST', f"/api/v1/conversations/{other['conversation_id']}/messages", {'body': 'Next event'})[1]
      kind, payload = next_update(other_stream)
      self.assertEqual((kind, payload['id']), ('message', probe['message']['id']))
      view = next(c for c in guest.call('GET', '/api/v1/conversations')[1]['conversations'] if c['id'] == cid)
      self.assertEqual((view['unread_comment_count'], view['unread_comment_mention_count']), (2, 1))
      self.assertNotIn('mentions_owner', view['last'])

  def test_v22_to_v23_migration_and_restart_persistence(self):
    self.assertIn('message_mentions', backup.TABLES)
    self.assertEqual(SCHEMA_VERSION, 60)

    data_dir = Path(tmpdir())
    try:
      pre_clock = Clock()
      pre_env = {'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0'}
      settings = config.validate(config.load(env=pre_env))
      db_path = settings.db_path
      schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
      conn = sqlite3.connect(str(db_path))
      try:
        conn.executescript(schema_sql)
        conn.executescript(
          'DROP TABLE IF EXISTS message_mentions;'
          'DROP INDEX IF EXISTS ix_message_mentions_principal;'
          'DROP INDEX IF EXISTS ix_guest_projects_project;'
          'DROP INDEX IF EXISTS ix_guest_tasks_task;'
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '22');"
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
        )
        conn.commit()
      finally:
        conn.close()

      # Seed Owner, active granted guest, project, and pre-existing unread mentions on v22 BEFORE booting v23.
      conn = sqlite3.connect(str(db_path))
      conn.row_factory = sqlite3.Row
      try:
        from lyra_server import security as _sec
        now_ts = pre_clock()
        c_cur = conn.cursor()
        c_cur.execute("INSERT INTO principals(kind, handle, display_name, status, admitted_at, created_at) "
                      "VALUES ('owner', 'owner', 'Owner', 'admitted', ?, ?)", (now_ts, now_ts))
        owner_pid = c_cur.lastrowid
        c_cur.execute("INSERT INTO users(username, password_hash, role, status, principal_id, created_at) "
                      "VALUES ('owner', ?, 'admin', 'active', ?, ?)", (_sec.hash_password(PASSWORD), owner_pid, now_ts))
        c_cur.execute("INSERT INTO principals(kind, handle, display_name, status, admitted_at, created_at) "
                      "VALUES ('guest', 'legacy-g', 'Legacy Guest', 'admitted', ?, ?)", (now_ts, now_ts))
        legacy_pid = c_cur.lastrowid
        c_cur.execute("INSERT INTO users(username, password_hash, role, status, principal_id, created_at) "
                      "VALUES ('legacy-g', ?, 'guest', 'active', ?, ?)", (_sec.hash_password(PASSWORD), legacy_pid, now_ts))
        c_cur.execute("INSERT INTO projects(slug, name, description, status, created_at, updated_at) "
                      "VALUES ('prev22-proj', 'PreV22 Proj', '', 'active', ?, ?)", (now_ts, now_ts))
        pre_proj_id = c_cur.lastrowid
        c_cur.execute("INSERT INTO conversations(kind, dm_pair_key, project_id, created_at) "
                      "VALUES ('project', ?, ?, ?)", (f'p:{pre_proj_id}', pre_proj_id, now_ts))
        pre_cid = c_cur.lastrowid
        c_cur.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)',
                      (pre_cid, owner_pid))
        c_cur.execute('INSERT INTO guest_invites(code_hash, label, created_at, expires_at, redeemed_at, guest_id) '
                      "VALUES ('tok', 'Legacy', ?, ?, ?, ?)", (now_ts, now_ts + 3600, now_ts, legacy_pid))
        pre_inv_id = c_cur.lastrowid
        c_cur.execute('INSERT INTO guest_projects(invite_id, project_id) VALUES (?, ?)', (pre_inv_id, pre_proj_id))
        c_cur.execute('INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, mentions, created_at, delivered_at) '
                      "VALUES (?, ?, ?, 'Owner mentions @legacy-g', 'queue', 0, 'delivered', ?, ?, ?)",
                      (pre_cid, owner_pid, owner_pid, '["legacy-g"]', now_ts, now_ts))
        pre_mid_guest = c_cur.lastrowid
        c_cur.execute('INSERT INTO messages(conversation_id, sender_id, recipient_id, body, mode, priority, state, mentions, created_at, delivered_at) '
                      "VALUES (?, ?, ?, 'Pre-v22 mention @owner @legacy-g', 'queue', 0, 'delivered', ?, ?, ?)",
                      (pre_cid, legacy_pid, owner_pid, '["owner","legacy-g"]', now_ts + 1, now_ts + 1))
        pre_mid_owner = c_cur.lastrowid
        conn.commit()
      finally:
        conn.close()

      # Boot Lyra against v22 DB -> idempotent upgrade to v23 + mention backfill.
      clock = pre_clock
      env = pre_env
      app1 = Lyra(settings, clock=clock)
      httpd1 = LyraHTTPServer(app1)
      port1 = httpd1.server_address[1]
      settings.port = port1
      thread1 = threading.Thread(target=httpd1.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
      thread1.start()
      try:
        self.assertEqual(app1.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        tables = {r[0] for r in app1.db.all("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in app1.db.all("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn('message_mentions', tables)
        self.assertTrue({'ix_message_mentions_principal', 'ix_guest_projects_project', 'ix_guest_tasks_task'}.issubset(indexes))

        base1 = f'http://127.0.0.1:{port1}'
        owner1 = Client(base1)
        self.assertEqual(owner1.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD})[0], 200)
        # Verify Fix #3 backfill preserved pre-existing unread @owner & @legacy-g mentions and skipped self-mention.
        owner_pre_convs = {c['id']: c for c in owner1.call('GET', '/api/v1/conversations')[1]['conversations']}
        self.assertEqual(owner_pre_convs[pre_cid]['unread_mention_count'], 1)
        self.assertEqual(owner_pre_convs[pre_cid]['first_unread_mention_id'], pre_mid_owner)
        self.assertIs(owner_pre_convs[pre_cid]['last']['mentions_owner'], True)
        lg = Client(base1)
        self.assertEqual(lg.call('POST', '/api/v1/auth/guest/login', {'username': 'legacy-g', 'password': PASSWORD})[0], 200)
        lg_pre_convs = {c['id']: c for c in lg.call('GET', '/api/v1/conversations')[1]['conversations']}
        self.assertEqual(lg_pre_convs[pre_cid]['unread_mention_count'], 1)
        self.assertEqual(lg_pre_convs[pre_cid]['first_unread_mention_id'], pre_mid_guest)
        self.assertIs(lg_pre_convs[pre_cid]['last']['mentions_me'], False)
        proj = owner1.call('POST', '/api/v1/projects', {'name': 'Persist Proj'})[1]['project']
        inv_a = owner1.call('POST', '/api/v1/admin/guests/invites', {'label': 'PA', 'project_ids': [proj['id']]})[1]['code']
        inv_b = owner1.call('POST', '/api/v1/admin/guests/invites', {'label': 'PB', 'project_ids': [proj['id']]})[1]['code']
        ga = Client(base1)
        gb = Client(base1)
        self.assertEqual(ga.call('POST', '/api/v1/auth/guest/signup', {'code': inv_a, 'username': 'pa', 'password': PASSWORD})[0], 200)
        self.assertEqual(gb.call('POST', '/api/v1/auth/guest/signup', {'code': inv_b, 'username': 'pb', 'password': PASSWORD})[0], 200)
        dm = ga.call('POST', '/api/v1/messages', {'to': 'pb', 'body': 'Survives restart'})[1]['message']
        grp = ga.call('POST', f"/api/v1/conversations/{proj['conversation_id']}/messages", {'body': 'Ping @pb'})[1]['message']
      finally:
        app1.stop()
        httpd1.shutdown()
        httpd1.server_close()
        app1.db.close()

      # Restart Lyra on same data_dir and verify DM + mention state survive.
      settings2 = config.validate(config.load(env=env))
      app2 = Lyra(settings2, clock=clock)
      httpd2 = LyraHTTPServer(app2)
      settings2.port = httpd2.server_address[1]
      thread2 = threading.Thread(target=httpd2.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
      thread2.start()
      try:
        base2 = f'http://127.0.0.1:{settings2.port}'
        gb2 = Client(base2)
        self.assertEqual(gb2.call('POST', '/api/v1/auth/guest/login', {'username': 'pb', 'password': PASSWORD})[0], 200)
        msgs = gb2.call('GET', f"/api/v1/conversations/{dm['conversation_id']}/messages")[1]['messages']
        self.assertEqual([m['body'] for m in msgs], ['Survives restart'])
        convs = {c['id']: c for c in gb2.call('GET', '/api/v1/conversations')[1]['conversations']}
        self.assertEqual(convs[proj['conversation_id']]['unread_mention_count'], 1)
        self.assertEqual(convs[proj['conversation_id']]['first_unread_mention_id'], grp['id'])
      finally:
        app2.stop()
        httpd2.shutdown()
        httpd2.server_close()
        app2.db.close()
    finally:
      shutil.rmtree(data_dir, ignore_errors=True)
