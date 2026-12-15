"""Backend integration tests for Task #181: per-conversation pinned messages."""

import json
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import unittest
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup, config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.pins import MAX_PINS_PER_CONVERSATION  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_server import Clock, Client, PASSWORD, ServerCase, tmpdir  # noqa: E402


def _sse_frame(stream):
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


def _next_event(stream, target_event, *, limit=40):
  for _ in range(limit):
    ev, data = _sse_frame(stream)
    if ev == target_event:
      return ev, data
  raise AssertionError(f'Did not receive {target_event!r} within {limit} frames')


class PinsTests(ServerCase):
  admin_guests = '/api/v1/admin/guests'
  auth_guest = '/api/v1/auth/guest'

  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')

  def _enroll_guest(self, owner, username, **grants):
    st, inv = owner.call('POST', self.admin_guests + '/invites', {'label': username, **grants})
    self.assertEqual(st, 200, inv)
    c = Client(self.base)
    st, data = c.call('POST', self.auth_guest + '/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD, 'remember': True,
    })
    self.assertEqual(st, 200, data)
    c.pid = data['user']['principal_id']
    c.handle = data['user']['username']
    return c

  def _setup_project_and_task(self, owner, tag):
    pm = self.agent(owner, f'pm-{tag}')
    lead = self.agent(owner, f'lead-{tag}')
    outsider = self.agent(owner, f'out-{tag}')
    proj = self.api(owner, 'POST', 'projects', {
      'name': f'Pins Proj {tag}', 'pm_principal_id': pm.pid,
      'member_ids': [pm.pid, lead.pid],
    })['project']
    task = self.api(owner, 'POST', f"projects/{proj['id']}/tasks", {
      'title': f'Pins Task {tag}', 'leader_principal_id': lead.pid,
      'assignee_ids': [lead.pid],
    })['task']
    return proj, task, pm, lead, outsider

  def test_v26_to_v27_migration_backup_and_restart_persistence(self):
    self.assertIn('pinned_messages', backup.TABLES)
    self.assertEqual(SCHEMA_VERSION, 45)
    data_dir = Path(tmpdir())
    try:
      clock = Clock()
      env = {'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0'}
      settings = config.validate(config.load(env=env))
      conn = sqlite3.connect(str(settings.db_path))
      try:
        schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
        conn.executescript(schema_sql)
        conn.executescript(
          'DROP TRIGGER IF EXISTS tr_pinned_messages_msg_delete;'
          'DROP TRIGGER IF EXISTS tr_pinned_messages_msg_cancelled;'
          'DROP TRIGGER IF EXISTS tr_pinned_messages_msg_redact;'
          'DROP INDEX IF EXISTS ix_pinned_messages_conv;'
          'DROP INDEX IF EXISTS ix_pinned_messages_msg;'
          'DROP TABLE IF EXISTS pinned_messages;'
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '26');"
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
        )
        conn.commit()
      finally:
        conn.close()

      app1 = Lyra(settings, clock=clock)
      app1.init_admin('owner', PASSWORD, display_name='Owner')
      httpd1 = LyraHTTPServer(app1)
      settings.port = httpd1.server_address[1]
      t1 = threading.Thread(target=httpd1.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
      t1.start()
      base1 = f'http://127.0.0.1:{httpd1.server_address[1]}'
      try:
        with app1.db.lock:
          self.assertEqual(app1.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
          tables = {r[0] for r in app1.db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
          self.assertIn('pinned_messages', tables)
          idxs = {r[0] for r in app1.db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
          self.assertTrue({'ix_pinned_messages_conv', 'ix_pinned_messages_msg'}.issubset(idxs))
          trigs = {r[0] for r in app1.db.conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
          self.assertTrue({
            'tr_pinned_messages_msg_delete',
            'tr_pinned_messages_msg_cancelled',
            'tr_pinned_messages_msg_redact',
          }.issubset(trigs))
          self.assertIn('pinned_messages', backup.row_counts(settings.db_path))

        owner_c = Client(base1)
        st, _ = owner_c.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD})
        self.assertEqual(st, 200)
        st, inv = owner_c.call('POST', '/api/v1/admin/invites', {'display_name': 'Helper', 'handle': 'helper'})
        self.assertEqual(st, 200)
        ag = Client(base1, origin=None)
        st, j = ag.call('POST', '/api/v1/join', {
          'invite_code': inv['code'], 'client_key': 'ck-pin-mig-0123456789abcdef',
          'handle': 'helper', 'host': 'testhost', 'provider': 'test', 'runtime': 'echo',
          'connector': 'echo', 'address': 'echo://testhost/helper', 'modes': ['queue'],
        })
        self.assertEqual(st, 200, j)
        st, dm = owner_c.call('POST', '/api/v1/messages', {'to': 'helper', 'body': 'Keep this pinned across restart'})
        self.assertEqual(st, 200, dm)
        cid = dm['message']['conversation_id']
        mid = dm['message']['id']
        st, pres = owner_c.call('PUT', f'/api/v1/conversations/{cid}/pins/{mid}', {})
        self.assertEqual(st, 200, pres)
        self.assertEqual(pres['count'], 1)
      finally:
        httpd1.shutdown()
        httpd1.server_close()

      app2 = Lyra(settings, clock=clock)
      try:
        self.assertEqual(app2.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        owner_p = app2.owner_principal()
        loaded = app2.conversation_messages(owner_p, cid)
        self.assertEqual([p['message_id'] for p in loaded['pins']], [mid])
        self.assertTrue(loaded['can_pin'])
        self.assertEqual(loaded['pin_limit'], MAX_PINS_PER_CONVERSATION)
        snap = backup.backup(settings.db_path, data_dir / 'snap.sqlite')
        self.assertEqual(snap['rows']['pinned_messages'], 1)
      finally:
        app2.db.close()
    finally:
      shutil.rmtree(data_dir, ignore_errors=True)

  def test_crud_acls_cross_conv_and_embedded_load(self):
    owner = self.owner()
    proj, task, pm, lead, outsider = self._setup_project_and_task(owner, 'acl')
    # Create an agent_agent DM (read-only for owner)
    aa_msg = self.api(pm, 'POST', 'messages', {'to': lead.handle, 'body': 'Agent to agent secret note'})['message']
    aa_cid, aa_mid = aa_msg['conversation_id'], aa_msg['id']

    # Project chat writable by Owner and member agents; unreadable/unwritable by non-member outsider unless Senator/Consul
    p_msg1 = self.api(owner, 'POST', f"conversations/{proj['conversation_id']}/messages",
                      {'body': 'First project rule'})['message']
    self.clock.advance(1.0)
    p_msg2 = self.api(pm, 'POST', f"conversations/{proj['conversation_id']}/messages",
                      {'body': 'Second project rule'})['message']

    # Non-member Senator gets read-only access: can GET pins, rejected with 403 on write
    self.api(owner, 'POST', 'senate/senators', {'principal_id': outsider.pid})
    st, r = outsider.call('GET', f"/api/v1/conversations/{proj['conversation_id']}/pins")
    self.assertEqual(st, 200, r)
    self.assertFalse(r['can_pin'])
    st, err = outsider.call('PUT', f"/api/v1/conversations/{proj['conversation_id']}/pins/{p_msg1['id']}", {})
    self.assertEqual(st, 403, err)

    # Admitted member agent CAN pin via POST and PUT, Owner CAN pin via PUT
    st, r1 = pm.call('POST', f"/api/v1/conversations/{proj['conversation_id']}/pins",
                     {'message_id': p_msg1['id']})
    self.assertEqual(st, 200, r1)
    self.assertEqual(r1['count'], 1)
    self.assertTrue(r1['changed'])

    self.clock.advance(2.0)
    st, r2 = owner.call('PUT', f"/api/v1/conversations/{proj['conversation_id']}/pins/{p_msg2['id']}", {})
    self.assertEqual(st, 200, r2)
    self.assertEqual([p['message_id'] for p in r2['pins']], [p_msg2['id'], p_msg1['id']])

    # Included cleanly on conversation/thread load with newest-pin-first order
    loaded = self.api(owner, 'GET', f"conversations/{proj['conversation_id']}/messages?limit=10")
    self.assertTrue(loaded['can_pin'])
    self.assertEqual(loaded['pin_limit'], MAX_PINS_PER_CONVERSATION)
    self.assertEqual([p['message_id'] for p in loaded['pins']], [p_msg2['id'], p_msg1['id']])

    # Cross-conversation rejection (both pin and unpin)
    st, err = owner.call('PUT', f"/api/v1/conversations/{task['conversation_id']}/pins/{p_msg1['id']}", {})
    self.assertEqual(st, 404, err)
    self.assertEqual(err['error'], 'message_not_in_conversation')
    st, err = owner.call('DELETE', f"/api/v1/conversations/{task['conversation_id']}/pins/{p_msg1['id']}")
    self.assertEqual(st, 404, err)
    self.assertEqual(err['error'], 'message_not_in_conversation')

    # Agent-to-agent chat: Owner gets 403 read_only on write, but agents in it can pin
    st, err = owner.call('PUT', f'/api/v1/conversations/{aa_cid}/pins/{aa_mid}', {})
    self.assertEqual(st, 403, err)
    self.assertEqual(err['error'], 'read_only')
    loaded_aa = self.api(owner, 'GET', f'conversations/{aa_cid}/messages')
    self.assertFalse(loaded_aa['can_pin'])
    st, aa_pin = pm.call('PUT', f'/api/v1/conversations/{aa_cid}/pins/{aa_mid}', {})
    self.assertEqual(st, 200, aa_pin)
    self.assertEqual([p['message_id'] for p in self.api(owner, 'GET', f'conversations/{aa_cid}/pins')['pins']], [aa_mid])

    # Guest ACLs: can read granted chat (filtered with guest_person), 403 on write, opaque 404 on ungranted chat
    guest_p = self._enroll_guest(owner, 'pin-guest-p', project_ids=[proj['id']])
    st, gp_res = guest_p.call('GET', f"/api/v1/conversations/{proj['conversation_id']}/pins")
    self.assertEqual(st, 200, gp_res)
    self.assertFalse(gp_res['can_pin'])
    self.assertEqual(len(gp_res['pins']), 2)
    self.assertNotIn('role', gp_res['pins'][0]['pinned_by'])
    self.assertNotIn('role', gp_res['pins'][0]['message']['sender'])
    g_loaded = self.api(guest_p, 'GET', f"conversations/{proj['conversation_id']}/messages")
    self.assertFalse(g_loaded['can_pin'])
    self.assertNotIn('role', g_loaded['pins'][0]['pinned_by'])
    st, err = guest_p.call('PUT', f"/api/v1/conversations/{proj['conversation_id']}/pins/{p_msg1['id']}", {})
    self.assertEqual(st, 403, err)
    st, err = guest_p.call('DELETE', f"/api/v1/conversations/{proj['conversation_id']}/pins/{p_msg1['id']}")
    self.assertEqual(st, 403, err)
    st, err = guest_p.call('GET', f'/api/v1/conversations/{aa_cid}/pins')
    self.assertEqual((st, err['error']), (404, 'not_found'))
    self.assertEqual((st, err), guest_p.call('GET', '/api/v1/conversations/99999999/pins'))

    # Human DM ACLs: Owner + granted guest sharing project share a DM; writable while active, read-only if revoked
    st, dm = owner.call('POST', '/api/v1/messages', {'to': guest_p.handle, 'body': 'Welcome guest'})
    self.assertEqual(st, 200, dm)
    hdm_cid, hdm_mid = dm['message']['conversation_id'], dm['message']['id']
    st, hpin = owner.call('PUT', f'/api/v1/conversations/{hdm_cid}/pins/{hdm_mid}', {})
    self.assertEqual(st, 200, hpin)
    st, hlist = guest_p.call('GET', f'/api/v1/conversations/{hdm_cid}/pins')
    self.assertEqual(st, 200, hlist)
    self.assertEqual([p['message_id'] for p in hlist['pins']], [hdm_mid])
    self.api(owner, 'DELETE', f'admin/guests/{guest_p.pid}')
    st, herr = owner.call('DELETE', f'/api/v1/conversations/{hdm_cid}/pins/{hdm_mid}')
    self.assertEqual(st, 403, herr)
    self.assertEqual(herr['error'], 'read_only')

    # Comment-thread reply cannot be pinned (422)
    st, cmt = owner.call('POST', f"/api/v1/messages/{p_msg1['id']}/comments", {
      'quote_text': 'First', 'anchor_kind': 'body', 'body': 'Follow-up thread reply',
    })
    self.assertEqual(st, 200, cmt)
    cmt_mid = cmt['message']['id']
    st, cerr = owner.call('PUT', f"/api/v1/conversations/{proj['conversation_id']}/pins/{cmt_mid}", {})
    self.assertEqual(st, 422, cerr)

  def test_cap_20_idempotency_and_deletion_redaction_cleanup(self):
    owner = self.owner()
    ag = self.agent(owner, 'cap-agent')
    mids = []
    cid = None
    for i in range(21):
      self.clock.advance(1.0)
      msg = self.api(owner, 'POST', 'messages', {'to': ag.handle, 'body': f'Message #{i + 1}'})['message']
      cid = msg['conversation_id']
      mids.append(msg['id'])

    # Pin first 20 messages
    for idx in range(20):
      self.clock.advance(1.0)
      st, res = owner.call('PUT', f'/api/v1/conversations/{cid}/pins/{mids[idx]}', {})
      self.assertEqual(st, 200, res)
      self.assertEqual(res['count'], idx + 1)

    # 21st distinct message hits 409 cap
    st, err = owner.call('PUT', f'/api/v1/conversations/{cid}/pins/{mids[20]}', {})
    self.assertEqual(st, 409, err)
    self.assertEqual(err['error'], 'pin_limit_reached')
    self.assertIn('20 messages are pinned here', err['message'])
    self.assertEqual(self.api(owner, 'GET', f'conversations/{cid}/pins')['count'], 20)

    # Re-pinning an already pinned message succeeds idempotently even at cap 20 (preserves original pinned_by/at & emits no event)
    before_ev = self.app.events.latest_id()
    orig_pin = next(p for p in self.api(owner, 'GET', f'conversations/{cid}/pins')['pins'] if p['message_id'] == mids[0])
    self.clock.advance(5.0)
    st, idem = ag.call('PUT', f'/api/v1/conversations/{cid}/pins/{mids[0]}', {})
    self.assertEqual(st, 200, idem)
    self.assertFalse(idem['changed'])
    self.assertEqual(idem['pin']['pinned_by']['id'], orig_pin['pinned_by']['id'])
    self.assertEqual(idem['pin']['pinned_at'], orig_pin['pinned_at'])
    self.assertEqual(self.app.events.latest_id(), before_ev)

    # Unpinning an unpinned message succeeds idempotently (changed=False, no SSE event)
    st, u_noop = owner.call('DELETE', f'/api/v1/conversations/{cid}/pins/{mids[20]}')
    self.assertEqual(st, 200, u_noop)
    self.assertFalse(u_noop['changed'])
    self.assertEqual(self.app.events.latest_id(), before_ev)

    # Unpinning mids[0] frees slot for mids[20]
    st, u1 = owner.call('DELETE', f'/api/v1/conversations/{cid}/pins/{mids[0]}')
    self.assertEqual(st, 200, u1)
    self.assertTrue(u1['changed'])
    self.assertEqual(u1['count'], 19)
    st, add21 = owner.call('PUT', f'/api/v1/conversations/{cid}/pins/{mids[20]}', {})
    self.assertEqual(st, 200, add21)
    self.assertEqual(add21['count'], 20)

    # Cancel waiting message cleans up its pin and emits 'pin' unpin event; cannot pin cancelled message
    st, cancel_res = owner.call('POST', f'/api/v1/messages/{mids[1]}/cancel', {'reason': 'withdrawn'})
    self.assertEqual(st, 200, cancel_res)
    pins_after_cancel = self.api(owner, 'GET', f'conversations/{cid}/pins')
    self.assertEqual(pins_after_cancel['count'], 19)
    self.assertNotIn(mids[1], [p['message_id'] for p in pins_after_cancel['pins']])
    recent_evs = self.app.events.since(before_ev)
    self.assertTrue(any(e['type'] == 'pin' and e['payload'].get('action') == 'unpin'
                        and e['payload'].get('message_id') == mids[1] for e in recent_evs))
    st, cerr = owner.call('PUT', f'/api/v1/conversations/{cid}/pins/{mids[1]}', {})
    self.assertEqual(st, 409, cerr)

    # Direct message redaction (empty body without attachments) and deletion clean up pins via triggers
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET body='' WHERE id=?", (mids[2],))
      c.execute('DELETE FROM messages WHERE id=?', (mids[3],))
    pins_after_db = self.api(owner, 'GET', f'conversations/{cid}/pins')
    self.assertEqual(pins_after_db['count'], 17)
    remaining_ids = {p['message_id'] for p in pins_after_db['pins']}
    self.assertNotIn(mids[2], remaining_ids)
    self.assertNotIn(mids[3], remaining_ids)

  def test_sse_pin_delivery_owner_and_guest_scope(self):
    owner = self.owner()
    proj, _task, pm, _lead, _outsider = self._setup_project_and_task(owner, 'sse')
    other = self.agent(owner, 'private-agent')
    m_shared = self.api(pm, 'POST', f"conversations/{proj['conversation_id']}/messages",
                        {'body': 'Important announcement'})['message']
    m_priv = self.api(owner, 'POST', 'messages', {'to': other.handle, 'body': 'Owner private pin'})['message']

    guest = self._enroll_guest(owner, 'pin-sse-guest', project_ids=[proj['id']])
    guest_req = urllib.request.Request(f'{self.base}/api/v1/events')
    owner_req = urllib.request.Request(f'{self.base}/api/v1/events')
    guest_stream = guest.opener.open(guest_req, timeout=5)
    owner_stream = owner.opener.open(owner_req, timeout=5)
    try:
      # Drain guest initial workspace event
      _next_event(guest_stream, 'workspace')

      # 1. Private DM pin: Owner receives 'pin', Guest does NOT receive it
      st, p_priv = owner.call('PUT', f"/api/v1/conversations/{m_priv['conversation_id']}/pins/{m_priv['id']}", {})
      self.assertEqual(st, 200, p_priv)
      ev_o, data_o = _next_event(owner_stream, 'pin')
      self.assertEqual(ev_o, 'pin')
      self.assertEqual((data_o['action'], data_o['conversation_id'], data_o['message_id']),
                       ('pin', m_priv['conversation_id'], m_priv['id']))

      # 2. Shared project pin: both Owner and Guest receive 'pin'; verify Guest never saw private pin
      st, p_shared = pm.call('PUT', f"/api/v1/conversations/{proj['conversation_id']}/pins/{m_shared['id']}", {})
      self.assertEqual(st, 200, p_shared)
      _, data_o2 = _next_event(owner_stream, 'pin')
      self.assertEqual(data_o2['message_id'], m_shared['id'])

      seen_guest_pins = []
      for _ in range(20):
        ev_g, data_g = _sse_frame(guest_stream)
        if ev_g == 'pin':
          seen_guest_pins.append(data_g)
          if data_g.get('message_id') == m_shared['id']:
            break
      self.assertEqual(len(seen_guest_pins), 1)
      self.assertEqual(seen_guest_pins[0], {
        'type': 'pin',
        'action': 'pin',
        'conversation_id': proj['conversation_id'],
        'message_id': m_shared['id'],
      })

      # 3. Unpin in shared project emits 'unpin' to Guest
      st, u_shared = owner.call('DELETE', f"/api/v1/conversations/{proj['conversation_id']}/pins/{m_shared['id']}")
      self.assertEqual(st, 200, u_shared)
      _, data_gu = _next_event(guest_stream, 'pin')
      self.assertEqual(data_gu, {
        'type': 'pin',
        'action': 'unpin',
        'conversation_id': proj['conversation_id'],
        'message_id': m_shared['id'],
      })
    finally:
      guest_stream.close()
      owner_stream.close()


if __name__ == '__main__':
  unittest.main()
