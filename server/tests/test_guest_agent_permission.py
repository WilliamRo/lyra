"""Task #311: Guest can_message_agents switch (default OFF), schema v43, revocation cleanup & enforcement."""
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import sys
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from schema_fixtures import as_v47
from test_billing import load_script  # noqa: E402
import test_mcp as _tm  # noqa: E402
from test_mcp_events import FakeHook, MENTION, EVENT, SECRET  # noqa: E402
from test_server import Client, PASSWORD, ServerCase, tmpdir  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402


SAMPLE_HOME = PurePosixPath('/', 'home', 'maskfixture')


def _drain_claims(app, agent_client):
  items = []
  while True:
    res = agent_client.call('POST', '/api/v1/deliveries/claim?wait=0', {})[1]
    if not res or not res.get('message'):
      return items
    items.append(res)
    app.db.conn.execute('SELECT 1')


class GuestAgentPermissionMigrationTests(ServerCase):
  def test_v42_upgrade_default_off_idempotent_downgrade_and_backup_roundtrip(self):
    self.assertEqual(SCHEMA_VERSION, 66)
    self.assertIn('guest_invites', backup.TABLES)
    o = self.owner()
    proj = self.api(o, 'POST', 'projects', {'name': 'Migr'})['project']
    inv_off = self.api(o, 'POST', 'admin/guests/invites', {'label': 'InvOff', 'project_ids': [proj['id']]})
    inv_on = self.api(o, 'POST', 'admin/guests/invites', {
      'label': 'InvOn', 'project_ids': [proj['id']], 'can_message_agents': True,
    })
    open_off = self.api(o, 'POST', 'admin/guests/invites', {'label': 'OpenOff', 'project_ids': [proj['id']]})
    open_on = self.api(o, 'POST', 'admin/guests/invites', {
      'label': 'OpenOn', 'project_ids': [proj['id']], 'can_message_agents': True,
    })
    self.assertFalse(inv_off['can_message_agents'])
    self.assertTrue(inv_on['can_message_agents'])
    for code, uname in ((inv_off['code'], 'migr_off'), (inv_on['code'], 'migr_on')):
      c = Client(self.base)
      self.api(c, 'POST', 'auth/guest/signup', {'code': code, 'username': uname, 'password': PASSWORD})

    # CHECK constraint rejects invalid values
    with self.assertRaises(sqlite3.IntegrityError):
      with self.app.db.tx() as cx:
        cx.execute('UPDATE guest_invites SET can_message_agents=2 WHERE id=?', (open_on['invite_id'],))

    # Backup / restore round-trip preserves 0 and 1
    d = Path(tmpdir())
    snap = d / 'snap.sqlite'
    copy_db = d / 'copy.sqlite'
    restored = d / 'restored.sqlite'
    self.assertEqual(backup.backup(self.app.settings.db_path, snap)['rows'],
                     backup.restore(snap, restored)['rows'])
    rc = Database(restored)
    try:
      rows = {r['id']: r['can_message_agents'] for r in rc.all('SELECT id, can_message_agents FROM guest_invites')}
      self.assertEqual(rows[inv_off['invite_id']], 0)
      self.assertEqual(rows[inv_on['invite_id']], 1)
      self.assertEqual(rows[open_off['invite_id']], 0)
      self.assertEqual(rows[open_on['invite_id']], 1)
    finally:
      rc.close()

    with self.app.db.lock:
      dst = sqlite3.connect(str(copy_db))
      try:
        self.app.db.conn.backup(dst)
      finally:
        dst.close()

    as_v47(copy_db)
    self.assertEqual(load_script('downgrade_v47').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(copy_db), '--export', str(d / 'v45_export.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(copy_db), '--export', str(d / 'v44_export.json'), '--yes']), 0)
    script = load_script('downgrade_v43')
    export = d / 'v43_export.json'
    # Dry-run leaves DB and export untouched
    self.assertEqual(script.main([str(copy_db), '--export', str(export)]), 0)
    self.assertFalse(export.exists())

    # Existing export or fsync error aborts cleanly without mutating DB
    export.write_text('keep')
    self.assertEqual(script.main([str(copy_db), '--export', str(export), '--yes']), 2)
    self.assertEqual(export.read_text(), 'keep')
    export.unlink()
    with mock.patch.object(script.os, 'fsync', side_effect=OSError('disk error')), self.assertRaises(OSError):
      script.main([str(copy_db), '--export', str(export), '--yes'])
    raw = sqlite3.connect(str(copy_db))
    try:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '43')
    finally:
      raw.close()
    export.unlink()

    # Successful offline downgrade to v42
    self.assertEqual(script.main([str(copy_db), '--export', str(export), '--yes']), 0)
    if os.name != 'nt':
      self.assertEqual(export.stat().st_mode & 0o777, 0o600)
    exported = json.loads(export.read_text('utf-8'))
    self.assertEqual(exported['schema_version'], 43)
    exp_ids = {r['id'] for r in exported['tables']['guest_invites']}
    self.assertEqual(exp_ids, {inv_on['invite_id'], open_on['invite_id']})
    # Second run refuses non-v43 DB
    self.assertEqual(script.main([str(copy_db), '--export', str(d / 'second.json'), '--yes']), 2)

    raw = sqlite3.connect(str(copy_db))
    try:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '42')
      self.assertNotIn('can_message_agents', [r[1] for r in raw.execute('PRAGMA table_info(guest_invites)')])
      self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
      self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
    finally:
      raw.close()

    # Re-opening downgraded v42 DB migrates to v43; ALL existing redeemed guests & open invites default to 0!
    for _ in range(2):
      migrated = Database(copy_db)
      try:
        self.assertEqual(migrated._version(), 66)
        self.assertEqual(migrated.one("SELECT value FROM meta WHERE key='schema_version'")[0], '66')
        cols = {r[1] for r in migrated.all('PRAGMA table_info(guest_invites)')}
        self.assertIn('can_message_agents', cols)
        vals = {r['id']: r['can_message_agents'] for r in migrated.all('SELECT id, can_message_agents FROM guest_invites')}
        self.assertEqual(set(vals.values()), {0})
        migrated._migrate_v43()
        self.assertEqual(migrated.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(migrated.one('PRAGMA integrity_check')[0], 'ok')
      finally:
        migrated.close()


class GuestAgentPermissionBehaviorTests(ServerCase):
  serial = 0
  _http = _tm.McpPhase1Tests._http
  _json_req = _tm.McpPhase1Tests._json_req
  _login_owner = _tm.McpPhase1Tests._login_owner
  _dcr_to_token = _tm.McpPhase1Tests._dcr_to_token
  _rpc = _tm.McpPhase1Tests._rpc

  def setUp(self):
    type(self).serial += 1
    tag = str(self.serial)
    self.clock.advance(3601)
    self._old_coalesce = self.settings.mcp_events_coalesce_sec
    self.settings.mcp_events_coalesce_sec = 0.0
    self.addCleanup(setattr, self.settings, 'mcp_events_coalesce_sec', self._old_coalesce)
    self.o = self.owner()
    self.pm = self.agent(self.o, 'pm' + tag)
    self.lead = self.agent(self.o, 'lead' + tag)
    self.peer = self.agent(self.o, 'peer' + tag)
    self.noguest = self.agent(self.o, 'noguest' + tag, checkin=False)
    self.checkin(self.noguest, capabilities={'images': True, 'files': True, 'guest_turns': False})
    self.proj = self.api(self.o, 'POST', 'projects', {
      'name': 'PermProj' + tag,
      'pm_principal_id': self.pm.pid,
      'member_ids': [self.pm.pid, self.lead.pid, self.peer.pid, self.noguest.pid],
    })['project']
    self.task = self.api(self.o, 'POST', f"projects/{self.proj['id']}/tasks", {
      'title': 'PermTask' + tag,
      'leader_principal_id': self.lead.pid,
      'assignee_ids': [self.pm.pid, self.lead.pid, self.peer.pid, self.noguest.pid],
    })['task']
    self.pcid = self.proj['conversation_id']
    self.tcid = self.task['conversation_id']
    self.alice = self._signup_guest('alice' + tag, project_ids=[self.proj['id']])
    self.carol = self._signup_guest('carol' + tag, project_ids=[self.proj['id']])
    other_proj = self.api(self.o, 'POST', 'projects', {'name': 'OtherProj' + tag, 'member_ids': [self.peer.pid]})['project']
    self.outsider = self._signup_guest('dave' + tag, project_ids=[other_proj['id']])
    self.bearer = Client(self.base, origin=None)

  def _signup_guest(self, handle, **grants):
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'label': handle, **grants})['code']
    c = Client(self.base)
    u = self.api(c, 'POST', 'auth/guest/signup', {'code': code, 'username': handle, 'password': PASSWORD})['user']
    c.pid = u['principal_id']
    c.handle = handle
    return c

  def _enable_guest_api(self, guest):
    self.api(self.o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
    self.bearer.token = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']

  def _new_mcp_seat(self, handle, display_name):
    old_pub = self.settings.public_url
    old_cs = self.settings.cookie_secure
    self.settings.public_url = _tm.PUBLIC_URL
    self.settings.cookie_secure = '0'
    try:
      owner_jar, _ = self._login_owner(self.base, self.settings)
      _cid, tok, seat = self._dcr_to_token(
        self.base, self.app, self.settings, owner_jar=owner_jar,
        display_name=display_name, handle=handle, client_name=f'c_{handle}', state=f's_{handle}',
      )
      return tok['access_token'], seat
    finally:
      self.settings.public_url = old_pub
      self.settings.cookie_secure = old_cs

  def _subscribe_mcp(self, seat_tok, conv_id, event_name):
    res = self._rpc(self.base, seat_tok, {
      'jsonrpc': '2.0', 'id': 1, 'method': 'events/subscribe',
      'params': {
        'name': event_name,
        'arguments': {'conversation_id': conv_id} if event_name == EVENT else {},
        'delivery': {'mode': 'webhook', 'url': f'https://hooks.example.test/{seat_tok[-6:]}', 'secret': SECRET},
        'cursor': None,
      },
    })
    self.assertEqual(res[0], 200, res)
    return res[2]['result']['id']

  def _deliveries(self, mid):
    return self.app.db.all('SELECT * FROM message_deliveries WHERE message_id=? ORDER BY id', (mid,))

  def test_off_by_default_skips_all_agent_deliveries_and_mcp_wakeups_while_keeping_humans(self):
    # Admin listing & REST validation (Owner-only + strict bool)
    accounts = self.api(self.o, 'GET', 'admin/guests')
    alice_rec = next(r for r in accounts['guests'] if r['guest_id'] == self.alice.pid)
    self.assertIs(alice_rec['can_message_agents'], False)
    self.assertEqual(self.api(self.alice, 'GET', 'admin/guests', expected=403)['error'], 'forbidden')
    self.assertEqual(self.api(self.pm, 'PATCH', f'admin/guests/{self.alice.pid}', {'can_message_agents': True}, expected=403)['error'], 'admin_only')
    self.assertEqual(self.api(self.alice, 'PATCH', f'admin/guests/{self.alice.pid}', {'can_message_agents': True}, expected=403)['error'], 'forbidden')
    for bad in ('true', 1, 0, None, []):
      self.assertEqual(self.api(self.o, 'POST', 'admin/guests/invites', {'label': 'Bad', 'can_message_agents': bad}, 422)['error'], 'bad_permission')
      self.assertEqual(self.api(self.o, 'PATCH', f'admin/guests/{self.alice.pid}', {'can_message_agents': bad}, 422)['error'], 'bad_permission')

    # Guest board + conversations expose permission & suppress default_lead
    gboard = self.api(self.alice, 'GET', 'board')
    self.assertIs(gboard['viewer']['can_message_agents'], False)
    for conv in self.api(self.alice, 'GET', 'conversations')['conversations']:
      if conv['kind'] in ('project', 'task'):
        self.assertIsNone(conv['default_lead'])
    self.assertIsNone(self.api(self.alice, 'GET', f'conversations/{self.tcid}')['conversation']['default_lead'])

    # Configure MCP event subscriptions on pmmcp (lyra.dm.received + lyra.mention.received)
    hook = FakeHook()
    self.app._mcp_events_post = hook
    pm_tok, pm_seat = self._new_mcp_seat('pmmcp', 'PM MCP')
    self.api(self.o, 'PATCH', f"projects/{self.proj['id']}", {
      'member_ids': [self.pm.pid, self.lead.pid, self.peer.pid, self.noguest.pid, pm_seat['id']],
    })
    self._subscribe_mcp(pm_tok, self.pcid, EVENT)
    self._subscribe_mcp(pm_tok, self.pcid, MENTION)

    self._enable_guest_api(self.alice)
    # Seed an agent message and a question card for reply & comment tests
    pm_msg = self.api(self.pm, 'POST', f'conversations/{self.pcid}/messages', {'body': 'PM note to quote'})['message']
    q_spec = {'title': 'Signoff', 'can_answer': 'guests',
              'questions': [{'label': 'Approved?', 'type': 'choice', 'options': ['Yes', 'No']}]}
    q_msg = self.api(self.pm, 'POST', f'conversations/{self.pcid}/messages', {
      'body': '```lyra-questions\n' + json.dumps(q_spec) + '\n```',
    })['message']
    for agent in (self.pm, self.lead, self.peer):
      _drain_claims(self.app, agent)

    with mock.patch.object(self.app, 'delivery_cv_notify', wraps=self.app.delivery_cv_notify) as notify_spy:
      # 1. Plain project & task posts (no PM/task leader default routing)
      p_plain = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': 'Project hello'})['message']
      t_plain = self.api(self.alice, 'POST', f'conversations/{self.tcid}/messages', {'body': 'Task hello'})['message']
      # 2. Reply to agent message
      a_reply = self.api(self.alice, 'POST', f"messages/{pm_msg['id']}/reply", {'body': 'Reply to PM'})['message']
      # 3. Explicit agent mention + human mention (@carol + @owner)
      mentioned = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {
        'body': f'@{self.pm.handle} @{self.peer.handle} @pmmcp @{self.carol.handle} @owner @unknown please look',
      })['message']
      # 4. Question card answer (card closes for humans, 0 agent deliveries)
      q_answer = self.api(self.alice, 'POST', f"messages/{q_msg['id']}/reply", {
        'body': '**Answers: Signoff**\n- **Approved?:** Yes',
      })['message']
      # 5. Comment create & reply with target_principal_id + agent mention -> comment saves, 0 deliveries, target_override ignored!
      st_c1, c1 = self.alice.call('POST', f"/api/v1/messages/{pm_msg['id']}/comments", {
        'quote_text': 'PM note', 'body': f'@{self.peer.handle} review note', 'target_principal_id': self.peer.pid,
      })
      self.assertEqual(st_c1, 200, c1)
      tid = c1['thread']['id']
      self.assertEqual(c1['thread']['default_target']['id'], self.pm.pid)
      st_c2, c2 = self.alice.call('POST', f'/api/v1/comments/{tid}/messages', {
        'body': 'Followup without agents', 'target_principal_id': self.peer.pid,
      })
      self.assertEqual(st_c2, 200, c2)
      self.assertEqual(c2['thread']['default_target']['id'], self.pm.pid)
      # 6. Guest REST API & Guest MCP read_post
      g_rest = self.api(self.bearer, 'POST', f'conversations/{self.pcid}/messages', {
        'body': f'@{self.pm.handle} @pmmcp via guest rest',
      })['message']
      st_mcp, mcp_res = self.bearer.call('POST', '/mcp', {
        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
        'params': {'name': 'send_message', 'arguments': {'conversation_id': self.pcid, 'body': f'@{self.peer.handle} via guest mcp'}},
      })
      self.assertEqual(st_mcp, 200, mcp_res)
      self.assertFalse(mcp_res['result']['isError'], mcp_res)
      g_mcp = mcp_res['result']['structuredContent']['message']

      notify_spy.assert_not_called()

    all_off = (p_plain, t_plain, a_reply, mentioned, q_answer, c1['message'], c2['message'], g_rest, g_mcp)
    for m in all_off:
      self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (m['id'],))[0], 'delivered', m)
      self.assertEqual(m.get('deliveries', []), [], m)
      self.assertEqual(self._deliveries(m['id']), [], m)
      self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM reactions WHERE message_id=?', (m['id'],))[0], 0)
      self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM mcp_event_outbox WHERE message_id=?', (m['id'],))[0], 0)

    # Agents get 0 claims
    for agent in (self.pm, self.lead, self.peer):
      self.assertEqual(_drain_claims(self.app, agent), [])

    # Question card closed cleanly & recorded answer
    self.assertEqual(self.api(self.alice, 'GET', 'questions/open')['questions'], [])
    # Human mentions still notified Carol & Owner
    m_rows = {r['principal_id'] for r in self.app.db.all('SELECT principal_id FROM message_mentions WHERE message_id=?', (mentioned['id'],))}
    self.assertEqual(m_rows, {self.carol.pid, self.app.owner_principal()['id']})
    # Owner comment reply later still routes cleanly to preserved default_target (pm)
    st_oc, oc = self.o.call('POST', f'/api/v1/comments/{tid}/messages', {'body': 'Owner chime'})
    self.assertEqual(st_oc, 200, oc)
    self.assertEqual([d['recipient_id'] for d in self._deliveries(oc['message']['id'])], [self.pm.pid])
    _drain_claims(self.app, self.pm)

    # Boundary invariants unchanged when OFF: steer forbidden, agent_guest one-way, human_dm works
    self.assertEqual(self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': 's', 'mode': 'steer'}, 403)['error'], 'steer_forbidden')
    self.api(self.pm, 'POST', 'messages', {'to': self.alice.pid, 'body': 'One-way note'})
    self.assertEqual(self.api(self.alice, 'POST', 'messages', {'to': self.pm.pid, 'body': 'dm'}, 403)['error'], 'guest_dm_one_way')
    dm = self.api(self.alice, 'POST', 'messages', {'to': self.carol.pid, 'body': 'Hi Carol'})['message']
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (dm['id'],))[0], 'delivered')

    # Check redaction still works on private content
    priv = self.api(self.pm, 'POST', f'conversations/{self.pcid}/messages', {'body': f'secret at {SAMPLE_HOME}/notes.txt'})['message']
    alice_read = self.api(self.alice, 'GET', f'conversations/{self.pcid}/messages')['messages']
    seen_priv = next(m for m in alice_read if m['id'] == priv['id'])
    self.assertIn(MASK, seen_priv['body'])
    self.assertNotIn('maskfixture', seen_priv['body'])

  def test_enable_standalone_patch_targeted_sse_persistence_and_revoke_cleanup(self):
    self._enable_guest_api(self.alice)
    hook = FakeHook()
    self.app._mcp_events_post = hook
    seat_tok, mcp_seat = self._new_mcp_seat('mcppeer', 'MCP Peer')
    self.api(self.o, 'PATCH', f"projects/{self.proj['id']}", {
      'member_ids': [self.pm.pid, self.lead.pid, self.peer.pid, self.noguest.pid, mcp_seat['id']],
    })
    self._subscribe_mcp(seat_tok, self.pcid, MENTION)

    # Past message created while OFF must NOT be redelivered when turned ON later
    past_off = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': 'Sent while OFF'})['message']

    cursor = self.app.events.latest_id()
    self.api(self.o, 'PATCH', f'admin/guests/{self.alice.pid}', {'can_message_agents': True})
    evs = [e for e in self.app.events.since(cursor) if e['type'] == 'guest_scope']
    # Targeted SSE: ONLY alice gets guest_scope (carol is not re-synced on permission-only change)
    self.assertEqual([e['payload']['guest_id'] for e in evs], [self.alice.pid])

    # Turning ON does not redeliver past OFF message
    self.assertEqual(self._deliveries(past_off['id']), [])

    # Standalone PATCH preserved project grants & API ceiling/token
    self.api(self.bearer, 'GET', f'conversations/{self.pcid}/messages')
    self.assertEqual(next(r for r in self.api(self.o, 'GET', 'admin/guests')['guests'] if r['guest_id'] == self.alice.pid)['api_ceiling'], 'read_post')

    # Scope PATCH still emits guest_scope to affected peers
    cursor = self.app.events.latest_id()
    self.api(self.o, 'PATCH', f'admin/guests/{self.alice.pid}', {'project_ids': [self.proj['id']]})
    scope_gids = {e['payload']['guest_id'] for e in self.app.events.since(cursor) if e['type'] == 'guest_scope'}
    self.assertEqual(scope_gids, {self.alice.pid, self.carol.pid})

    # Persistence across Reset code and Disable / Re-enable
    rst = self.api(self.o, 'POST', f'admin/guests/{self.alice.pid}/reset', {})
    self.api(self.alice, 'POST', 'auth/guest/reset', {'code': rst['code'], 'password': PASSWORD})
    self.assertTrue(self.app.db.one('SELECT can_message_agents FROM guest_invites WHERE guest_id=?', (self.alice.pid,))[0])
    self.api(self.o, 'DELETE', f'admin/guests/{self.alice.pid}')
    self.assertTrue(self.app.db.one('SELECT can_message_agents FROM guest_invites WHERE guest_id=?', (self.alice.pid,))[0])
    self.api(self.o, 'POST', f'admin/guests/{self.alice.pid}/enable', {})
    self.api(self.alice, 'POST', 'auth/guest/login', {'username': self.alice.handle, 'password': PASSWORD})
    self.assertTrue(self.api(self.alice, 'GET', 'board')['viewer']['can_message_agents'])
    self.assertEqual(self.api(self.alice, 'GET', f'conversations/{self.tcid}')['conversation']['default_lead']['id'], self.lead.pid)

    # While ON: noguest (guest_turns=False) is STILL skipped, eligible agents receive deliveries & wakeups
    skip_msg = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': f'@{self.noguest.handle} hi'})['message']
    self.assertEqual(self._deliveries(skip_msg['id']), [])

    with mock.patch.object(self.app, 'delivery_cv_notify', wraps=self.app.delivery_cv_notify) as notify_spy:
      # M1: pinned message with 1 unclaimed waiting delivery -> flips to delivered cleanly, stays pinned!
      m1 = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': f'@{self.pm.handle} pin this'})['message']
      self.api(self.o, 'POST', f'conversations/{self.pcid}/pins', {'message_id': m1['id']})
      # M2: 1 claimed waiting delivery (lead) + 1 unclaimed waiting delivery (peer) -> keeps lead, deletes peer
      m2 = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': f'@{self.lead.handle} @{self.peer.handle} mixed'})['message']
      c_lead = self.claim(self.lead)
      self.assertEqual(c_lead['message']['id'], m2['id'])
      # M3: 1 delivered (pm) + 1 unclaimed waiting (peer) -> syncs to delivered
      m3 = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': f'@{self.pm.handle} @{self.peer.handle} half-done'})['message']
      _ = self.claim(self.pm)  # claims m1 first
      self.assertEqual(_.get('message', {}).get('id'), m1['id'])
      # Re-seed M1 unleased cleanly using a fresh M1b for the unclaimed test, and deliver M3's pm row
      c_pm_m3 = self.claim(self.pm)
      self.assertEqual(c_pm_m3['message']['id'], m3['id'])
      self.api(self.pm, 'POST', f"deliveries/{c_pm_m3['lease_id']}/delivered", {})
      m1_unclaimed = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': f'@{self.pm.handle} pinned unclaimed'})['message']
      self.api(self.o, 'POST', f'conversations/{self.pcid}/pins', {'message_id': m1_unclaimed['id']})
      # M4: comment thread message with unclaimed waiting delivery
      st_m4, m4 = self.alice.call('POST', f"/api/v1/messages/{m1_unclaimed['id']}/comments", {
        'quote_text': 'pinned unclaimed', 'body': f'@{self.pm.handle} comment ping',
      })
      self.assertEqual(st_m4, 200, m4)
      # M5: queued MCP event outbox row (claimed before revocation, processed AFTER 1 -> 0 flip)
      m5 = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': '@mcppeer check this'})['message']
      _drain_claims(self.app, self.pm)
      # Wait: keep m1_unclaimed & m4's unclaimed deliveries intact by checking ONLY mcppeer outbox claim!
      claims = self.app.mcp_events_claim(limit=5)
      self.assertTrue(claims)
      self.assertGreater(notify_spy.call_count, 0)

    # Re-create fresh m1_unclaimed + m4 since _drain_claims above drained pm
    m1_pin = self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': f'@{self.pm.handle} stay pinned'})['message']
    self.api(self.o, 'POST', f'conversations/{self.pcid}/pins', {'message_id': m1_pin['id']})
    st_mc, mc = self.alice.call('POST', f"/api/v1/messages/{m1_pin['id']}/comments", {
      'quote_text': 'stay pinned', 'body': f'@{self.pm.handle} comment wait',
    })
    self.assertEqual(st_mc, 200, mc)
    mc_id = mc['message']['id']

    # Queue another MCP outbox row (unclaimed) for M6 before flipping 1 -> 0
    self.api(self.alice, 'POST', f'conversations/{self.pcid}/messages', {'body': '@mcppeer second ping'})

    # Now flip 1 -> 0!
    cur_rev = self.app.events.latest_id()
    self.api(self.o, 'PATCH', f'admin/guests/{self.alice.pid}', {'can_message_agents': False})
    rev_evs = self.app.events.since(cur_rev)

    # M1_pin: unclaimed waiting deleted, state='delivered', NOT cancelled, stays pinned!
    self.assertEqual(self._deliveries(m1_pin['id']), [])
    m1_row = self.app.db.one('SELECT state, state_reason, delivered_at FROM messages WHERE id=?', (m1_pin['id'],))
    self.assertEqual(m1_row['state'], 'delivered')
    self.assertIsNone(m1_row['state_reason'])
    self.assertIsNotNone(m1_row['delivered_at'])
    pins = self.api(self.o, 'GET', f'conversations/{self.pcid}/pins')['pins']
    self.assertTrue(any(p['message_id'] == m1_pin['id'] for p in pins), pins)
    self.assertTrue(any(e['type'] == 'message_state' and e['payload'].get('id') == m1_pin['id']
                        and e['payload'].get('state') == 'delivered' and e['payload'].get('recipient_ids') == []
                        for e in rev_evs), rev_evs)

    # M4 (mc): unclaimed comment waiting deleted, comment_thread_id in message_state event
    self.assertEqual(self._deliveries(mc_id), [])
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mc_id,))[0], 'delivered')
    self.assertTrue(any(e['type'] == 'message_state' and e['payload'].get('id') == mc_id
                        and e['payload'].get('comment_thread_id') == mc['thread']['id']
                        for e in rev_evs), rev_evs)

    # M2: leased lead delivery preserved, unclaimed peer deleted
    self.assertEqual([(d['recipient_id'], d['state']) for d in self._deliveries(m2['id'])], [(self.lead.pid, 'waiting')])
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (m2['id'],))[0], 'waiting')

    # M3: already-delivered pm delivery preserved, unclaimed peer deleted -> synced to delivered
    self.assertEqual([(d['recipient_id'], d['state']) for d in self._deliveries(m3['id'])], [(self.pm.pid, 'delivered')])
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (m3['id'],))[0], 'delivered')

    # Process both claimed M5 and freshly-claimed M6 MCP outbox rows AFTER revocation -> dropped cleanly, sub stays active!
    claims2 = self.app.mcp_events_claim(limit=5)
    for cl in claims + claims2:
      self.assertEqual(self.app.mcp_events_process(cl), 'guest_agent_disabled')
    self.assertEqual(hook.events(), [])
    sub_row = self.app.db.one('SELECT status FROM mcp_event_subscriptions WHERE principal_id=?', (mcp_seat['id'],))
    self.assertEqual(sub_row['status'], 'active')


if __name__ == '__main__':
  import unittest
  unittest.main()
